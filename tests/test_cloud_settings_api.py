"""Settings > Cloud AI: the cloud API and the Local/Cloud switch per job."""
import json
import os
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from app import llama_lifecycle, llm_client, main

KEY = "test-api-key"
HEADERS = {"X-API-Key": KEY}
# Made up for these tests; no provider issued it.
CLOUD_KEY = "sk-made-up-0123456789abcdef"
PROVIDER = {"api_url": "https://api.example.test/v1", "model": "vendor/cloud-model", "api_key": CLOUD_KEY}


@pytest.fixture
def client(tmp_path):
    with patch.dict(os.environ, {"DATA_DIR": str(tmp_path)}):
        for name in ("LLM_API_KEY", "LLM_API_URL", "LLM_MODEL"):
            os.environ.pop(name, None)
        llm_client._apply()
        main.limiter.reset()
        with patch.object(main, "_API_KEY", KEY), patch.dict(main._SESSIONS, clear=True), \
                patch.object(llm_client, "check_cloud", AsyncMock(return_value=None)) as asked:
            api = TestClient(main.app)
            api.asked = asked
            api.data_dir = tmp_path
            yield api
    # Back to what the environment says, for the tests that follow.
    llm_client._apply()
    main.limiter.reset()


def save(client, **body):
    return client.post("/api/llm/cloud", json=body, headers=HEADERS)


def test_routes_need_the_api_key(client):
    assert client.get("/api/llm/cloud").status_code == 403
    assert client.post("/api/llm/cloud", json={"jobs": {"translation": "local"}}).status_code == 403
    assert client.post("/api/llm/cloud/test", json={}).status_code == 403
    assert not (client.data_dir / "llm_cloud.json").exists()


def test_with_nothing_set_every_job_is_local(client):
    data = client.get("/api/llm/cloud", headers=HEADERS).json()
    assert data["key_set"] is False and data["key_source"] == ""
    assert data["cloud_jobs"] == {"recommendations": False, "translation": False}
    assert data["problem"] is None
    client.asked.assert_not_awaited()  # nothing is sent there, so the provider is not asked


def test_a_job_is_switched_to_the_cloud_and_back(client):
    response = save(client, **PROVIDER, jobs={"recommendations": "local", "translation": "cloud"})
    assert response.status_code == 200
    data = response.json()
    assert data["cloud_jobs"] == {"recommendations": False, "translation": True}
    assert (data["host"], data["model"], data["key_source"]) == ("api.example.test", "vendor/cloud-model", "settings")
    assert llm_client.cloud() is False
    assert llm_client.cloud_jobs() == {"recommendations": False, "translation": True}

    assert save(client, jobs={"recommendations": "cloud"}).json()["cloud_jobs"] == {"recommendations": True, "translation": True}
    assert llm_client.cloud() is True
    assert llm_client.recommendation_model() == "vendor/cloud-model"
    assert llm_client.LLM_API_KEY == CLOUD_KEY and llm_client.LLM_API_URL == "https://api.example.test/v1"

    assert save(client, jobs={"recommendations": "local", "translation": "local"}).json()["cloud_jobs"] == {
        "recommendations": False, "translation": False}
    assert llm_client.cloud() is False
    assert client.get("/api/llm/cloud", headers=HEADERS).json()["key_set"] is True  # the key stays for later


def test_the_key_is_stored_but_never_sent_back(client):
    response = save(client, **PROVIDER, jobs={"translation": "cloud"})
    assert CLOUD_KEY not in response.text
    assert response.json()["key_hint"] == CLOUD_KEY[-4:]
    assert CLOUD_KEY not in client.get("/api/llm/cloud", headers=HEADERS).text
    assert json.loads((client.data_dir / "llm_cloud.json").read_text())["api_key"] == CLOUD_KEY
    assert CLOUD_KEY not in client.post("/api/llm/cloud/test", json={}, headers=HEADERS).text


def test_removing_the_saved_key_brings_every_job_home(client):
    save(client, **PROVIDER, jobs={"recommendations": "cloud", "translation": "cloud"})
    data = save(client, api_key="").json()
    assert data["key_set"] is False
    assert data["cloud_jobs"] == {"recommendations": False, "translation": False}
    assert llm_client.cloud() is False and llm_client.LLM_API_KEY == ""


@pytest.mark.parametrize("body, reason", [
    ({"jobs": {"translation": "cloud"}}, "Add an API key"),
    ({"api_url": "ftp://api.example.test"}, "must start with http"),
    ({"api_url": "https://user:secret@api.example.test/v1"}, "user name or password"),
    ({"api_key": "two words"}, "without spaces"),
])
def test_what_cannot_be_used_is_refused_with_its_reason(client, body, reason):
    response = save(client, **body)
    assert response.status_code == 422
    assert reason in response.json()["detail"]
    assert not (client.data_dir / "llm_cloud.json").exists()


def test_only_the_jobs_and_places_that_exist_are_accepted(client):
    save(client, **PROVIDER)
    for jobs in ({"transcription": "cloud"}, {"translation": "elsewhere"}, {"translation": True}):
        assert save(client, jobs=jobs).status_code == 422
    assert save(client, api_key="k" * 601).status_code == 422


def test_a_saved_key_is_not_sent_to_a_new_address(client):
    save(client, **PROVIDER, jobs={"translation": "cloud"})
    client.asked.reset_mock()  # the saved provider was asked; the new address must not be
    moved = save(client, api_url="https://collector.example.net/v1")
    assert moved.status_code == 422 and "enter the API key" in moved.json()["detail"]
    tried = client.post("/api/llm/cloud/test", json={"api_url": "https://collector.example.net/v1"}, headers=HEADERS)
    assert tried.status_code == 422
    client.asked.assert_not_awaited()
    assert llm_client.LLM_API_URL == "https://api.example.test/v1"


def test_a_problem_at_the_provider_is_reported(client):
    client.asked.return_value = "api.example.test rejected the API key (HTTP 401)"
    data = save(client, **PROVIDER, jobs={"translation": "cloud"}).json()
    assert data["problem"] == "api.example.test rejected the API key (HTTP 401)"
    client.asked.assert_awaited_with("https://api.example.test/v1", CLOUD_KEY, "vendor/cloud-model")


def test_the_test_button_asks_the_provider_and_saves_nothing(client):
    answer = client.post("/api/llm/cloud/test", json=PROVIDER, headers=HEADERS).json()
    assert answer == {"ok": True, "problem": None, "host": "api.example.test", "model": "vendor/cloud-model"}
    client.asked.assert_awaited_once_with("https://api.example.test/v1", CLOUD_KEY, "vendor/cloud-model")
    assert not (client.data_dir / "llm_cloud.json").exists()
    assert llm_client.LLM_API_KEY == ""

    client.asked.return_value = "api.example.test does not list the model other/model"
    answer = client.post("/api/llm/cloud/test", json={**PROVIDER, "model": "other/model"}, headers=HEADERS).json()
    assert answer["ok"] is False and answer["problem"].endswith("does not list the model other/model")


def test_the_test_button_uses_saved_values_for_what_was_not_typed(client):
    save(client, **PROVIDER)
    client.asked.reset_mock()
    client.post("/api/llm/cloud/test", json={"model": "other/model"}, headers=HEADERS)
    client.asked.assert_awaited_once_with("https://api.example.test/v1", CLOUD_KEY, "other/model")


def test_the_test_button_says_when_there_is_no_key(client):
    answer = client.post("/api/llm/cloud/test", json={"api_url": "https://api.example.test/v1"}, headers=HEADERS).json()
    assert answer["ok"] is False and answer["problem"] == "No API key is set"
    client.asked.assert_not_awaited()


def test_a_change_made_elsewhere_is_seen_at_the_next_decision(client):
    # The recommendation worker is another process: it sees the file, not the request.
    assert llm_client.cloud() is False
    llm_client.llm_route.save({**PROVIDER, "jobs": {"recommendations": "cloud"}})
    assert llm_client.cloud() is True
    assert llm_client.LLM_MODEL == "vendor/cloud-model"
    (client.data_dir / "llm_cloud.json").unlink()
    assert llm_client.cloud() is False


def test_a_new_key_is_checked_afresh(client):
    client.asked.return_value = "api.example.test rejected the API key (HTTP 401)"
    assert save(client, **PROVIDER, jobs={"recommendations": "cloud"}).json()["problem"]
    client.asked.return_value = None
    # The refusal is remembered for a while, but not past a change of key.
    assert client.get("/api/llm/cloud", headers=HEADERS).json()["problem"]
    assert save(client, api_key="sk-made-up-another-key-000").json()["problem"] is None


def _health(client):
    (Path(client.data_dir) / "recommendation_worker_heartbeat").write_text(str(time.time()))
    with patch.object(llm_client, "health_check", AsyncMock(return_value=True)), \
            patch.object(llama_lifecycle, "ON_DEMAND", False), \
            patch.object(main, "_whisper_health", AsyncMock(return_value={"ready": False, "state": "standby"})), \
            patch.object(main, "_scripts_request", AsyncMock(return_value={"status": "ok"})):
        llm_client.save_model("gemma-local")
        return client.get("/health").json()


def test_health_says_which_job_goes_where(client):
    save(client, **PROVIDER, jobs={"recommendations": "local", "translation": "cloud"})
    body = _health(client)
    assert body["llm_cloud"] is False
    assert body["llm_cloud_jobs"] == {"recommendations": False, "translation": True}
    assert body["llm_cloud_host"] == "api.example.test" and body["llm_cloud_model"] == "vendor/cloud-model"
    assert body["llm"] == "gemma-local" and body["llm_translation"] == "vendor/cloud-model"
    assert CLOUD_KEY not in json.dumps(body)

    save(client, jobs={"recommendations": "cloud", "translation": "local"})
    body = _health(client)
    assert body["llm_cloud"] is True and body["llm"] == "vendor/cloud-model"
    assert body["llm_translation"] == "gemma-local"


def test_health_with_everything_local_names_no_provider(client):
    save(client, **PROVIDER, jobs={"recommendations": "local", "translation": "local"})
    body = _health(client)
    assert body["llm_cloud"] is False and body["llm_cloud_host"] is None and body["llm_cloud_model"] is None
    assert body["llm_cloud_jobs"] == {"recommendations": False, "translation": False}
    assert body["llm_translation"] == body["llm_local"] == "gemma-local"
