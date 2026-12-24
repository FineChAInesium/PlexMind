"""Recommendation fixes from the December audit: say what reached Plex."""
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app import cache, main, plex_sync, recommender

RECS = [{"title": "Severance", "year": 2022, "type": "tv"}, {"title": "Dune", "year": 2021, "type": "movie"}]


@pytest.fixture
def files(tmp_path):
    with patch.object(cache, "FEEDBACK_FILE", tmp_path / "feedback.json"), \
            patch.object(cache, "SHOWN_RECS_FILE", tmp_path / "shown.json"):
        yield tmp_path


def test_only_delivered_picks_are_suppressed(files):
    assert plex_sync.mark_delivered("7", RECS, {"mode": "playlist_error", "error": "no token"}) == []
    assert cache.get_shown_recs("7") == {}
    delivered = plex_sync.mark_delivered("7", RECS, {"mode": "playlist_partial", "unmatched": ["Dune"]})
    assert delivered == ["Severance"]
    assert set(cache.get_shown_recs("7")) == {"severance"}


def test_generating_alone_does_not_suppress(files):
    source = (recommender.__file__)
    text = open(source, encoding="utf-8").read()
    assert "cache.mark_shown_recs, user_id" not in text.split("async def get_recommendations", 1)[1]


def _client():
    return TestClient(main.app)


def test_sync_endpoint_reports_failure_instead_of_success(files):
    with patch.object(main, "_API_KEY", "k"), \
            patch.object(recommender, "get_recommendations", AsyncMock(return_value=RECS)), \
            patch.object(main.plex_client, "get_users", return_value=[{"id": "7", "username": "bo"}]), \
            patch.object(main.plex_client, "get_user_token", return_value="tok"), \
            patch.object(plex_sync, "sync_to_plex", return_value={"mode": "playlist_error", "error": "replacement resolved no items"}):
        res = _client().post("/api/users/7/sync", headers={"X-API-Key": "k"})
    assert res.status_code == 502 and "did not reach Plex" in res.json()["detail"]
    assert cache.get_shown_recs("7") == {}


def test_sync_endpoint_reports_partial_and_counts_what_arrived(files):
    with patch.object(main, "_API_KEY", "k"), \
            patch.object(recommender, "get_recommendations", AsyncMock(return_value=RECS)), \
            patch.object(main.plex_client, "get_users", return_value=[{"id": "7", "username": "bo"}]), \
            patch.object(main.plex_client, "get_user_token", return_value="tok"), \
            patch.object(plex_sync, "sync_to_plex", return_value={"mode": "playlist", "matched": 1, "unmatched": ["Dune"]}):
        body = _client().post("/api/users/7/sync", headers={"X-API-Key": "k"}).json()
    assert body["status"] == "partial" and body["delivered"] == 1


def test_latest_feedback_wins_and_can_be_removed(files):
    cache.add_feedback("7", "Dune", "dislike")
    cache.add_feedback("7", "Dune", "like")
    assert [f["rating"] for f in cache.get_user_feedback("7")] == ["like"]
    assert recommender._feedback_excluded(cache.get_user_feedback("7")) == set()
    with patch.object(main, "_API_KEY", "k"):
        res = _client().delete("/api/users/7/feedback", params={"title": "dune"}, headers={"X-API-Key": "k"})
    assert res.json()["removed"] == 2 and cache.get_user_feedback("7") == []


def _rate(value, account_id):
    payload = {"event": "media.rate", "rating": value, "Metadata": {"title": "Dune"}, "Account": {"id": account_id}}
    with patch.dict("os.environ", {"PLEXMIND_WEBHOOK_SECRET": "s"}):
        return TestClient(main.app, client=("192.168.2.20", 5)).post(
            "/webhook", params={"webhook_secret": "s"}, data={"payload": json.dumps(payload)})


def test_the_owners_plex_ratings_count_for_the_owner(files):
    assert _rate(10, 1).json()["action"] == "feedback_recorded"
    assert cache.get_user_feedback("admin")[0]["rating"] == "like"
    assert cache.get_user_feedback("1") == []
    _rate(4, 1)          # 2 stars
    assert cache.get_user_feedback("admin")[0]["rating"] == "dislike"
    assert _rate(5, 1).json()["action"] == "none"   # 2.5 stars says little


def test_plex_genres_fill_in_without_tmdb():
    empty = AsyncMock(return_value=[None])
    with patch.object(recommender.tmdb_client, "enrich_batch", empty), \
            patch.object(recommender.imdb_client, "enrich_batch", empty):
        meta = asyncio.run(recommender._enrich_all([("Dune", 2021, "movie")], [["Science Fiction"]]))
    assert meta[0]["genres"] == ["Science Fiction"]


def test_a_failed_engagement_check_is_unknown_not_keep():
    with patch.object(plex_sync, "PlexServer", side_effect=OSError("plex down")):
        assert plex_sync.user_has_engaged_with_recs("7", "tok") is None


def test_dashboard_generation_waits_while_a_media_job_holds_the_gpu(files):
    from app import scheduler
    with patch.object(main, "_API_KEY", "k"), \
            patch.object(scheduler, "_gpu_lock_held", return_value=True), \
            patch.object(cache, "cache_get", return_value=None), \
            patch.object(recommender, "get_recommendations", AsyncMock(return_value=RECS)) as generate:
        res = _client().get("/api/users/7/recommendations", params={"force": True}, headers={"X-API-Key": "k"})
    assert res.status_code == 409 and "using the GPU" in res.json()["detail"]
    generate.assert_not_called()
    with patch.object(main, "_API_KEY", "k"), \
            patch.object(scheduler, "_gpu_lock_held", return_value=True), \
            patch.object(cache, "cache_get", return_value=RECS), \
            patch.object(recommender, "get_recommendations", AsyncMock(return_value=[dict(r, reason="x") for r in RECS])):
        assert _client().get("/api/users/7/recommendations", headers={"X-API-Key": "k"}).status_code == 200


def test_cloud_generation_does_not_wait_for_the_gpu(files):
    # With a cloud API the request loads nothing on the GPU a media job holds.
    from app import llm_client, scheduler
    with patch.object(main, "_API_KEY", "k"), \
            patch.object(llm_client, "CLOUD", True), \
            patch.object(scheduler, "_gpu_lock_held", return_value=True), \
            patch.object(cache, "cache_get", return_value=None), \
            patch.object(recommender, "get_recommendations",
                         AsyncMock(return_value=[dict(r, reason="x") for r in RECS])) as generate:
        res = _client().get("/api/users/7/recommendations", params={"force": True}, headers={"X-API-Key": "k"})
    assert res.status_code == 200
    generate.assert_called_once()
