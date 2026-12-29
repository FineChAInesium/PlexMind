"""A list has to look like the taste it is for: a corner of that taste gets the
share of the list that it has of what was watched. Every title here is made up."""
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app import cache, plex_client, recommender, scheduler, taste, tmdb_client

SAGA = "Starfall"
SAGA_THEMES = ["starfall universe", "caped hero", "based on comic"]
SAGA_CAST = ["A. Vale", "B. Quill"]
# (watched film, genre, three themes): one corner of a taste each.
OTHERS = [
    ("Vault Night", "Thriller", ["heist", "crew", "vault"]),
    ("Dust Road", "Western", ["frontier", "duel", "cattle drive"]),
    ("Cold Cellar", "Horror", ["haunting", "cellar", "cult"]),
    ("Two Trains", "Romance", ["letters", "railway", "reunion"]),
    ("Last Trench", "War", ["trench", "brothers", "winter"]),
    ("Bench Nine", "Drama", ["courtroom", "jury", "appeal"]),
    ("Salt Kitchen", "Comedy", ["restaurant", "chef", "family business"]),
    ("High Camp Four", "Adventure", ["mountaineering", "storm", "rescue"]),
]


def film(title, genres, themes, people=(), related=(), year=2000, **extra):
    return {"title": title, "year": year, "media_type": "movie", "genres": list(genres), "keywords": list(themes),
            "cast": list(people), "related": list(related), **extra}


def saga_film(number, year, **extra):
    """One film of the made-up saga: its own film series each, as in a shared universe."""
    return film(f"{SAGA} {number}", ["Action", "Science Fiction"], [*SAGA_THEMES, f"chapter {number}"], SAGA_CAST,
                year=year, **extra)


def world(saga_watched=2, others_watched=8, saga_unwatched=7):
    """(watched films, unwatched films). The saga's films score far above the
    rest: TMDB lists them beside each other and they share themes and cast."""
    unwatched = [saga_film(100 + i, 2010 + i) for i in range(saga_unwatched)]
    links = [(f["title"], f["year"]) for f in unwatched]
    watched = [saga_film(i + 1, 2001 + i, related=links) for i in range(saga_watched)]
    for title, genre, themes in OTHERS[:others_watched]:
        watched.append(film(title, [genre], themes))
        for i in range(3):   # three more of the same corner, each a weaker match than a saga film
            kept = [t for j, t in enumerate(themes) if j != i]
            unwatched.append(film(f"{title} bis {i}", [genre], [*kept, f"{title} extra {i}"], year=2015 + i))
    return watched, unwatched


def is_saga(item) -> bool:
    return item["title"].startswith(SAGA)


def anchor_of(rec, candidates) -> str:
    return next(c["_matches"][0] for c in candidates if c["title"] == rec["title"])


def make_list(watched, unwatched, reply, max_recs=10, feedback=(), shown=None):
    """get_recommendations with Plex, the metadata providers and the model
    stubbed; the choosing itself is the real code. Returns (recs, candidates)."""
    by_title = {m["title"]: m for m in [*watched, *unwatched]}
    history = [plex_client.WatchedItem(title=m["title"], year=m["year"], media_type="movie", viewed_at=time.time())
               for m in watched]
    library = [{"title": m["title"], "year": m["year"], "media_type": "movie", "rating_key": m["title"], "plex_genres": []}
               for m in unwatched]
    handed = {}

    async def enrich(items, plex_genres=None):
        return [by_title[title] for title, _year, _kind in items]

    async def model(prompt, system=None):
        return reply(handed["candidates"]) if callable(reply) else reply

    real_prefilter = recommender._prefilter

    def prefilter(*args, **kwargs):
        handed["candidates"] = real_prefilter(*args, **kwargs)
        return handed["candidates"]

    with patch.object(recommender, "MAX_RECS", max_recs), \
            patch.object(cache, "cache_get", return_value=None), \
            patch.object(plex_client, "get_watch_history", return_value=history), \
            patch.object(plex_client, "get_in_progress_titles", return_value=set()), \
            patch.object(plex_client, "get_watched_rating_keys", return_value=set()), \
            patch.object(recommender, "_get_unwatched_library", return_value=library), \
            patch.object(recommender.tmdb_client, "get_trending", AsyncMock(return_value=[])), \
            patch.object(recommender, "_enrich_all", enrich), \
            patch.object(recommender, "_enrich_feedback", AsyncMock(return_value={})), \
            patch.object(recommender, "_prefilter", prefilter), \
            patch.object(cache, "get_shown_recs", return_value=dict(shown or {})), \
            patch.object(cache, "get_user_feedback", return_value=list(feedback)), \
            patch.object(recommender.llm_client, "generate_json", model), \
            patch.object(cache, "cache_set", MagicMock()), \
            patch.object(cache, "mark_shown_recs", MagicMock()):
        recs = asyncio.run(recommender.get_recommendations("admin", force=True))
    return recs, handed["candidates"]


def saga_first(candidates):
    """A model that names every saga film it was shown, then the rest in order."""
    ordered = sorted(candidates, key=lambda c: not is_saga(c))
    return [{"title": c["title"], "year": c["year"], "type": "movie", "reason": "x"} for c in ordered]


def top_of_the_list(candidates):
    return [{"title": c["title"], "year": c["year"], "type": "movie", "reason": "x"} for c in candidates]


def test_the_saga_scores_far_above_the_rest_which_is_what_made_lists_lopsided():
    watched, unwatched = world()
    profiles = [taste.profile(m) for m in watched]
    ranked = taste.Matcher(profiles, [], unwatched).rank(unwatched)
    assert all(is_saga(c) for c in ranked[:7])
    assert ranked[6]["_score"] > 2 * ranked[7]["_score"]


def test_a_corner_that_is_a_fifth_of_what_was_watched_gets_a_fifth_of_the_list():
    recs, candidates = make_list(*world(), saga_first)
    assert len(recs) == 9
    assert sum(is_saga(r) for r in recs) == 2          # 2 of 10 watched -> 2 of 9 picks, not 5 or 6
    others = [anchor_of(r, candidates) for r in recs if not is_saga(r)]
    assert len(set(others)) == len(others) == 7        # and the rest of the taste gets its places


def test_the_share_holds_whatever_the_model_picks():
    for reply in (saga_first, top_of_the_list, lambda c: [], lambda c: saga_first(c)[:4]):
        recs, _ = make_list(*world(), reply)
        assert len(recs) == 9 and sum(is_saga(r) for r in recs) == 2


def test_the_model_is_shown_no_more_of_a_corner_than_its_share_and_a_little_spare():
    _, candidates = make_list(*world(), top_of_the_list)
    saga = [c for c in candidates if is_saga(c)]
    assert len(saga) == 2 + taste.POOL_SPARE           # 4 of the 7, so the model still has a choice
    assert {c["_allowance"] for c in saga} == {2}
    assert all(len(c["_corner"]) == 3 for c in saga)   # each knows the other three
    assert all(c["_allowance"] == 1 for c in candidates if not is_saga(c))


def test_one_watched_film_of_a_saga_earns_one_pick():
    recs, _ = make_list(*world(saga_watched=1), saga_first)
    assert len(recs) == 9 and sum(is_saga(r) for r in recs) == 1


def test_a_taste_that_is_mostly_one_saga_keeps_a_list_that_is_mostly_that_saga():
    # Shares follow the taste: this is no fixed limit on a series.
    watched, unwatched = world(saga_watched=8, others_watched=2)
    recs, candidates = make_list(watched, unwatched, saga_first)
    assert {c["_allowance"] for c in candidates if is_saga(c)} == {7}   # 8 of 10 watched -> 7 of 9 picks
    assert len(recs) == 9 and sum(is_saga(r) for r in recs) == 7       # more than three lean on one watched film


def test_a_short_library_still_gives_a_full_list():
    watched, unwatched = world(others_watched=2)       # only 6 films outside the saga
    recs, _ = make_list(watched, unwatched, saga_first)
    assert len(recs) == 9                              # a full list beats a varied short one
    assert sum(is_saga(r) for r in recs) < 7           # and what is short is made up evenly, not all from the saga


def test_a_short_list_is_made_up_from_what_matches_before_what_matches_nothing():
    # Eight corners with one place each, nine places, and a model that named
    # three corners only: the ninth place goes to a second title of a corner,
    # not to a title that resembles nothing the user watched.
    watched, unwatched = world(saga_watched=0, saga_unwatched=0)
    strangers = [film(f"Stranger {i}", ["Documentary"], [f"topic {i}"]) for i in range(8)]

    def three_corners(candidates):
        return top_of_the_list([c for c in candidates if c["title"].startswith(("Vault Night", "Dust Road", "Cold Cellar"))])

    recs, candidates = make_list(watched, [*unwatched, *strangers], three_corners)
    assert sum(c["title"].startswith("Stranger") for c in candidates) == 4     # they do fill up what the model is shown
    assert len(recs) == 9 and not any(r["title"].startswith("Stranger") for r in recs)
    assert len({anchor_of(r, candidates) for r in recs}) == 8                 # every corner, and one of them twice


def test_what_matches_nothing_still_fills_a_list_that_would_be_short():
    watched, unwatched = world(saga_watched=0, saga_unwatched=0, others_watched=2)   # six films that match
    strangers = [film(f"Stranger {i}", ["Documentary"], [f"topic {i}"]) for i in range(8)]
    recs, _ = make_list(watched, [*unwatched, *strangers], lambda candidates: [])
    assert len(recs) == 9 and sum(r["title"].startswith("Stranger") for r in recs) == 3


def test_titles_that_matched_nothing_are_not_limited():
    strangers = [film(f"Stranger {i}", ["Documentary"], [f"topic {i}"]) for i in range(4)]
    matcher = taste.Matcher([taste.profile(film("Vault Night", ["Thriller"], ["heist"]))], [], strangers)
    matcher.rank(strangers)
    assert all(matcher.allowance(c, 9) is None for c in strangers)
    assert all(matcher.has_room(c, strangers, 9) for c in strangers)


def test_a_corner_is_what_resembles_each_other_or_leans_on_the_same_watched_title():
    watched, unwatched = world()
    profiles = [taste.profile(m) for m in watched]
    matcher = taste.Matcher(profiles, [], unwatched)
    matcher.rank(unwatched)
    saga = [c for c in unwatched if is_saga(c)]
    heist = [c for c in unwatched if c["title"].startswith("Vault Night")]
    western = [c for c in unwatched if c["title"].startswith("Dust Road")]
    assert matcher.same_corner(saga[0], saga[5]) and matcher.same_corner(heist[0], heist[2])
    assert not matcher.same_corner(saga[0], heist[0]) and not matcher.same_corner(heist[0], western[0])
    assert round(matcher.corner_share(profiles[0]), 2) == 0.20     # both watched saga films count together
    assert round(matcher.corner_share(profiles[2]), 2) == 0.10


def test_only_the_next_film_of_a_series_is_a_candidate():
    parts = [film(f"Trilogy {n}", ["Fantasy"], ["ring"], year=2000 + n, collection_id=77) for n in (3, 1, 2)]
    alone = film("Alone", ["Fantasy"], ["ring"])
    other = film("Other Series 2", ["Fantasy"], ["sword"], year=1990, collection_id=78)
    kept = recommender._next_in_series([*parts, alone, other])
    assert [c["title"] for c in kept] == ["Trilogy 1", "Alone", "Other Series 2"]


def series_candidates(feedback=(), shown=None):
    parts = [film(f"Trilogy {n}", ["Fantasy"], ["ring"], year=2000 + n, collection_id=77) for n in (1, 2, 3)]
    history_meta = [film("Watched", ["Fantasy"], ["ring"])]
    history = [SimpleNamespace(viewed_at=None)]
    with patch.object(recommender.cache, "get_user_feedback", return_value=list(feedback)):
        result = recommender._prefilter([*parts, film("Filler A", ["Fantasy"], ["ring"]), film("Filler B", ["Fantasy"], ["ring"])],
                                        history_meta, history, "u", set(), shown or {}, 40, 2)
    return sorted(c["title"] for c in result if c["title"].startswith("Trilogy"))


def test_a_series_moves_on_past_a_film_marked_watched_but_not_past_one_only_shown():
    assert series_candidates() == ["Trilogy 1"]
    assert series_candidates(feedback=[{"title": "Trilogy 1", "rating": "watched"}]) == ["Trilogy 2"]
    assert series_candidates(shown={"trilogy 1": time.time()}) == []   # part two does not jump the queue


def test_tmdb_says_which_film_series_a_film_belongs_to():
    async def details(collection):
        with patch.object(tmdb_client, "_get", AsyncMock(return_value={"title": "T", "belongs_to_collection": collection})):
            return await tmdb_client._enrich_movie(None, 1, {})

    in_series = asyncio.run(details({"id": 77, "name": "Trilogy"}))
    assert (in_series.in_collection, in_series.collection_id) == (True, 77)
    alone = asyncio.run(details(None))
    assert (alone.in_collection, alone.collection_id) == (False, None)


def test_the_list_says_how_alike_its_picks_are():
    make_list(*world(), saga_first)
    assert recommender.variety_of("admin") == {"picks": 9, "alike": 2}
    assert scheduler._event_log_line({"type": "user", "user": "u", "status": "ok", "recs": 10, "alike": 2}) \
        == "USER: u OK (10 recs, at most 2 alike)"
    assert scheduler._event_log_line({"type": "user", "user": "u", "status": "ok", "recs": 10}) == "USER: u OK (10 recs)"
