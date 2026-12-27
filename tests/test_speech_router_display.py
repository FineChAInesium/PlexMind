"""What the dashboard is told about the optional speech router
(plexmind/app/speech_router.py and the speech part of /health)."""
import asyncio
import importlib.util
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from app import main, speech_router, whisper_models

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("asr_router_for_display", ROOT / "asr" / "router.py")
router = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(router)

PAGE = (ROOT / "plexmind" / "app" / "static" / "index.html").read_text(encoding="utf-8")
DEFAULT = router.parse_routes(None)[0]      # what the router does when ASR_ROUTES is not set


# --- the same reading of ASR_ROUTES as the router's own ---------------------------

def test_the_tables_are_the_routers_own():
    assert speech_router.SUPPORTED == router.SUPPORTED
    assert speech_router.ALIASES == router.ALIASES
    assert speech_router.DEFAULT_ROUTES == router.DEFAULT_ROUTES
    assert set(speech_router.SUPPORTED) | {"whisper"} == set(router.ENGINES)


@pytest.mark.parametrize("spec", [
    None, "", "en=cohere", "en=cohere,zh=qwen", "EN = Cohere ; zh-TW=qwen", "eng=cohere,chi=qwen",
    "en=cohere,zh=qwen,zh=whisper", "ja=qwen,ru=cohere", "en=parakeet,zh=qwen", "nonsense", "=cohere", "en=",
    "yue=qwen,fr=cohere,en=whisper", "default", "default,zh=whisper,yue=whisper", "Default ; ru=qwen", "ja=qwen,default",
    "default=cohere",
])
def test_routes_are_read_as_the_router_reads_them(spec):
    assert speech_router.routes(spec) == router.parse_routes(spec)[0]


@pytest.mark.parametrize("value,on", [("1", True), ("true", True), (" On ", True), ("yes", True),
                                      ("0", False), ("", False), ("off", False), ("2", False)])
def test_it_is_on_for_the_values_the_supervisor_takes(value, on):
    assert speech_router.enabled({"ASR_ROUTER": value}) is on
    assert speech_router.enabled({}) is False


def test_what_the_container_environment_says():
    assert speech_router.describe() == {"routes": DEFAULT, "whisper_model": "turbo", "running": []}
    assert DEFAULT["en"] == "cohere" and DEFAULT["ja"] == "cohere" and DEFAULT["zh"] == "qwen" and "ru" not in DEFAULT
    described = speech_router.describe(["PATH=/usr/bin", "ASR_ROUTES=en=cohere", "ASR_WHISPER_MODEL=large-v3"])
    assert described == {"routes": {"en": "cohere"}, "whisper_model": "large-v3", "running": []}
    # Every language sent back to Whisper: the router is on and routes nothing.
    assert speech_router.describe(["ASR_ROUTES=en=whisper,zh=whisper"])["routes"] == {}


def test_the_running_routers_answer_wins():
    described = speech_router.describe(["ASR_ROUTES=en=cohere,zh=qwen"])
    answer = {"status": "ok", "routes": {"en": "cohere"}, "running": ["cohere", "whisper", "made-up"]}
    assert speech_router.with_answer(described, answer) == {"routes": {"en": "cohere"}, "whisper_model": "turbo", "running": ["cohere", "whisper"]}
    # Anything else that answers at that address changes nothing.
    for other in (None, [], "ok", {"status": "ok"}, {"routes": ["en"]}):
        assert speech_router.with_answer(described, other) == described


# --- the speech part of /health ---------------------------------------------------

class _Reply:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body

    def json(self):
        if self._body is None:
            raise ValueError("not JSON")
        return self._body


def _client(replies):
    """Stands in for httpx.AsyncClient: answers by the start of the address."""
    class Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers=None):
            for start, reply in replies.items():
                if url.startswith(start):
                    return reply
            raise OSError("nobody there")
    return Client


def _container(status, env):
    return _Reply(200, {"State": {"Running": status == "running", "Status": status}, "Config": {"Env": env}})


def _speech_health(replies, router_on=True):
    env = {"DOCKER_BROKER_URL": "http://broker.test", "PLEXMIND_BROKER_TOKEN": "made-up",
           "ASR_ROUTER": "1" if router_on else "0",
           "WHISPER_API_URL": "http://plexmind-asr:9000/asr" if router_on else "http://whisper:9000/asr",
           "WHISPER_CONTAINER_NAME": "plexmind-asr" if router_on else "whisper-asr-webservice"}
    with patch.dict(os.environ, env), patch.object(main.httpx, "AsyncClient", _client(replies)):
        return asyncio.run(main._whisper_health())


def test_on_standby_the_routes_come_from_the_containers_settings():
    health = _speech_health({"http://broker.test/containers/plexmind-asr/json": _container("exited", ["ASR_ROUTES=en=cohere,zh=qwen"])})
    assert health["state"] == "standby" and health["ready"] is False
    assert health["router"] == {"routes": {"en": "cohere", "zh": "qwen"}, "whisper_model": "turbo", "running": []}
    # The router's Whisper model, turbo when its container names none: this is
    # what the dashboard holds against WHISPER_MODEL before it lets a run start.
    assert health["actual_model"] == "turbo"


def test_the_routers_whisper_model_is_its_own_setting():
    health = _speech_health({"http://broker.test/containers/plexmind-asr/json":
                             _container("exited", ["ASR_MODEL=tiny", "ASR_WHISPER_MODEL=large-v3"])})
    assert health["actual_model"] == "large-v3" and health["router"]["whisper_model"] == "large-v3"


def test_while_it_runs_the_router_says_what_it_does():
    health = _speech_health({
        "http://broker.test/containers/plexmind-asr/json": _container("running", ["ASR_ROUTES=en=cohere,ru=cohere"]),
        "http://plexmind-asr:9000": _Reply(200, {"status": "ok", "routes": {"en": "cohere"}, "running": ["cohere"]}),
    })
    assert health["state"] == "ready" and health["ready"] is True
    assert health["router"] == {"routes": {"en": "cohere"}, "whisper_model": "turbo", "running": ["cohere"]}


def test_a_router_that_does_not_answer_is_still_named():
    health = _speech_health({"http://broker.test/containers/plexmind-asr/json": _container("running", [])})
    assert health["state"] == "starting" and health["router"]["routes"] == DEFAULT
    missing = _speech_health({"http://broker.test/containers/plexmind-asr/json": _Reply(404)})
    assert missing["state"] == "fault" and missing["router"] is not None


def test_with_the_router_off_whisper_is_reported_as_before():
    health = _speech_health({"http://broker.test/containers/whisper-asr-webservice/json":
                             _container("exited", ["ASR_MODEL=turbo", "ASR_WHISPER_MODEL=large-v3", "ASR_ROUTES=en=cohere"])},
                            router_on=False)
    assert health == {"ready": False, "state": "standby", "url": "http://whisper:9000/asr", "actual_model": "turbo", "router": None}


def test_transcription_may_start_with_the_router_on():
    inventory = {"models": ["turbo"], "configured_model": "turbo", "cache_dir": "/whisper-cache", "cache_available": True}
    replies = {"http://broker.test/containers/plexmind-asr/json": _container("exited", [])}
    env = {"DOCKER_BROKER_URL": "http://broker.test", "ASR_ROUTER": "1", "WHISPER_CONTAINER_NAME": "plexmind-asr",
           "WHISPER_API_URL": "http://plexmind-asr:9000/asr"}
    with patch.dict(os.environ, env), patch.object(main.httpx, "AsyncClient", _client(replies)), \
            patch.object(whisper_models, "discover", return_value=dict(inventory)):
        answer = asyncio.run(main.available_whisper_models())
    assert answer["ready_for_start"] is True and answer["actual_sidecar_model"] == "turbo"
    assert answer["router"]["routes"] == DEFAULT


# --- the page ---------------------------------------------------------------------

def test_the_tile_names_the_speech_models_only_while_the_router_is_on():
    assert '<span id="whisper-title" class="text-xs text-slate-400 shrink-0">Whisper</span>' in PAGE
    assert "const speechRouter = whisper?.router || null;" in PAGE
    assert "textContent = speechRouter ? 'Speech router' : 'Whisper ASR';" in PAGE
    assert "cohere: ['Cohere', 'Cohere Transcribe 2']" in PAGE and "qwen: ['Qwen', 'Qwen3-ASR 1.7B']" in PAGE


def test_settings_list_the_model_for_each_language_and_stay_hidden_otherwise():
    assert '<div id="speech-router-row" class="hidden">' in PAGE
    assert "getElementById('speech-router-row').classList.toggle('hidden', !router)" in PAGE
    start = PAGE.index("function renderSpeechRouter(router)")
    body = PAGE[start:PAGE.index("function updateHealthUI(h)")]
    # Names from a container's settings are written as text, never as markup.
    assert "innerHTML" not in body and "textContent = model" in body
    assert PAGE.index('id="speech-router-row"') > PAGE.index('id="whisper-model-note"')
    # One row for each model, not one for each of fifteen languages; the tile
    # gives a count in place of a long list.
    routes = PAGE[PAGE.index("function speechRoutes(router, full)"):start]
    assert "byModel" in routes and "`${names.length} languages`" in routes
    # The demo has no router, so the public page shows Whisper as it did.
    assert "whisper: { state: 'standby' }" in PAGE
