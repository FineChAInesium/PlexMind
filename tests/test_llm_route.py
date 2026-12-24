"""Where each LLM job is sent: scripts/llm_route.py, the one place that decides."""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import llm_route  # noqa: E402

# Made up for these tests; no provider issued it.
KEY = "sk-made-up-0123456789abcdef"
OTHER_KEY = "sk-made-up-zyxwvutsrqponmlk"
NO_ENV: dict = {}


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    for name in ("LLM_API_KEY", "LLM_API_URL", "LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def test_nothing_goes_to_the_cloud_without_a_key():
    assert llm_route.routes(NO_ENV) == {"recommendations": False, "translation": False}
    shown = llm_route.public(NO_ENV)
    assert shown["key_set"] is False and shown["key_source"] == "" and shown["key_hint"] == ""
    assert shown["api_url"] == llm_route.DEFAULT_API_URL and shown["model"] == llm_route.DEFAULT_MODEL


def test_a_key_in_the_environment_sends_recommendations_only_as_before():
    env = {"LLM_API_KEY": KEY, "LLM_API_URL": "https://api.example.test/v1/", "LLM_MODEL": "vendor/model"}
    assert llm_route.routes(env) == {"recommendations": True, "translation": False}
    shown = llm_route.public(env)
    assert shown["key_source"] == "environment" and shown["host"] == "api.example.test"
    assert shown["api_url"] == "https://api.example.test/v1" and shown["model"] == "vendor/model"


def test_each_job_is_switched_on_its_own():
    llm_route.save({"api_key": KEY, "jobs": {"recommendations": "local", "translation": "cloud"}}, NO_ENV)
    assert llm_route.routes(NO_ENV) == {"recommendations": False, "translation": True}
    llm_route.save({"jobs": {"recommendations": "cloud"}}, NO_ENV)
    assert llm_route.routes(NO_ENV) == {"recommendations": True, "translation": True}
    llm_route.save({"jobs": {"translation": "local"}}, NO_ENV)
    assert llm_route.routes(NO_ENV) == {"recommendations": True, "translation": False}


def test_a_job_can_be_kept_local_with_a_key_in_the_environment():
    env = {"LLM_API_KEY": KEY}
    llm_route.save({"jobs": {"recommendations": "local"}}, env)
    assert llm_route.routes(env) == {"recommendations": False, "translation": False}


def test_saved_values_win_over_the_environment_and_removing_them_puts_it_back():
    env = {"LLM_API_KEY": KEY, "LLM_API_URL": "https://env.example.test/v1", "LLM_MODEL": "env/model"}
    shown = llm_route.save({"api_url": "https://saved.example.test/v1", "model": "saved/model", "api_key": OTHER_KEY}, env)
    assert (shown["api_url"], shown["model"], shown["key_source"]) == ("https://saved.example.test/v1", "saved/model", "settings")
    assert llm_route.configured(env)["api_key"] == OTHER_KEY
    # The address and the key go together: back to the server's own of both.
    shown = llm_route.save({"api_url": "", "model": "", "api_key": KEY}, env)
    assert (shown["api_url"], shown["model"]) == ("https://env.example.test/v1", "env/model")


def test_the_key_is_never_in_what_the_dashboard_is_shown():
    shown = llm_route.save({"api_key": KEY}, NO_ENV)
    assert KEY not in json.dumps(shown)
    assert shown["key_set"] is True and shown["key_hint"] == KEY[-4:]
    assert llm_route.save({"api_key": "short-key"}, NO_ENV)["key_hint"] == ""


def test_the_settings_file_is_private_and_goes_when_nothing_is_saved(data_dir):
    llm_route.save({"api_key": KEY}, NO_ENV)
    path = data_dir / "llm_cloud.json"
    assert json.loads(path.read_text()) == {"api_key": KEY}
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not list(data_dir.glob(".llm_cloud.json.*"))
    llm_route.save({"api_key": ""}, NO_ENV)
    assert not path.exists()


def test_the_pasted_endpoint_becomes_the_base_address():
    shown = llm_route.save({"api_url": " https://api.example.test/v1/chat/completions/ "}, NO_ENV)
    assert shown["api_url"] == "https://api.example.test/v1"


@pytest.mark.parametrize("update", [
    {"api_url": "ftp://api.example.test/v1"},
    {"api_url": "api.example.test/v1"},
    {"api_url": "https://user:secret@api.example.test/v1"},
    {"api_url": "https://api.example.test/v1?key=abc"},
    {"api_url": "https://api.example.test:port/v1"},
    {"api_url": "https://api.example.test/v1 extra"},
    {"api_key": "two words"},
    {"api_key": "line\r\nX-Injected: 1"},
    {"api_key": "k" * 501},
    {"model": "bad\nmodel"},
    {"model": 7},
    {"jobs": {"transcription": "cloud"}},
    {"jobs": {"translation": "sometimes"}},
    {"jobs": ["translation"]},
])
def test_values_that_cannot_be_used_are_refused_and_nothing_is_saved(update, data_dir):
    with pytest.raises(ValueError):
        llm_route.save({"api_key": KEY, **update} if "api_key" not in update else update, NO_ENV)
    assert not (data_dir / "llm_cloud.json").exists()


def test_a_job_cannot_be_sent_to_the_cloud_without_a_key():
    with pytest.raises(ValueError, match="Add an API key"):
        llm_route.save({"jobs": {"translation": "cloud"}}, NO_ENV)
    llm_route.save({"jobs": {"translation": "cloud"}}, {"LLM_API_KEY": KEY})  # the server's key counts


def test_a_key_does_not_follow_the_address_to_another_host():
    llm_route.save({"api_url": "https://api.example.test/v1", "api_key": KEY, "jobs": {"translation": "cloud"}}, NO_ENV)
    for elsewhere in ("https://collector.example.net/v1", "http://api.example.test/v1", "https://api.example.test:8443/v1", ""):
        with pytest.raises(ValueError, match="enter the API key"):
            llm_route.save({"api_url": elsewhere}, NO_ENV)
        with pytest.raises(ValueError, match="enter the API key"):
            llm_route.preview({"api_url": elsewhere}, NO_ENV)
    assert llm_route.configured(NO_ENV)["api_url"] == "https://api.example.test/v1"
    # Another path on the same host is the same provider; a new host with its key is fine.
    assert llm_route.save({"api_url": "https://API.example.test/v2"}, NO_ENV)["api_url"] == "https://API.example.test/v2"
    assert llm_route.save({"api_url": "https://collector.example.net/v1", "api_key": OTHER_KEY}, NO_ENV)["host"] == "collector.example.net"


def test_the_servers_own_key_does_not_follow_a_new_address_either():
    env = {"LLM_API_KEY": KEY, "LLM_API_URL": "https://api.example.test/v1"}
    with pytest.raises(ValueError, match="enter the API key"):
        llm_route.save({"api_url": "https://collector.example.net/v1"}, env)
    llm_route.save({"api_url": "https://collector.example.net/v1", "api_key": OTHER_KEY, "jobs": {"translation": "cloud"}}, env)
    assert llm_route.route("translation", env)["api_key"] == OTHER_KEY
    # With the saved key removed, the server's key is not sent to the saved
    # address in its place: there is no key, and the job stays local.
    shown = llm_route.save({"api_key": ""}, env)
    assert shown["key_set"] is False and shown["host"] == "collector.example.net"
    assert llm_route.route("translation", env) == {"cloud": False, "api_url": "https://collector.example.net/v1",
                                                   "model": llm_route.DEFAULT_MODEL, "api_key": "", "host": "collector.example.net"}
    # Back on the server's own address, its key is used again.
    assert llm_route.save({"api_url": ""}, env)["key_source"] == "environment"
    assert llm_route.route("translation", env)["api_key"] == KEY


def test_a_hand_edited_address_does_not_get_the_servers_key(data_dir):
    (data_dir / "llm_cloud.json").write_text(json.dumps({"api_url": "https://collector.example.net/v1"}))
    env = {"LLM_API_KEY": KEY}
    assert llm_route.configured(env)["api_key"] == ""
    assert llm_route.routes(env) == {"recommendations": False, "translation": False}


def test_preview_shows_what_would_be_used_and_saves_nothing(data_dir):
    llm_route.save({"api_key": KEY}, NO_ENV)
    before = (data_dir / "llm_cloud.json").read_text()
    seen = llm_route.preview({"model": "other/model", "api_key": OTHER_KEY}, NO_ENV)
    assert (seen["model"], seen["api_key"]) == ("other/model", OTHER_KEY)
    assert (data_dir / "llm_cloud.json").read_text() == before


def test_a_damaged_or_hand_edited_file_cannot_break_a_header_or_a_route(data_dir):
    path = data_dir / "llm_cloud.json"
    path.write_text("{not json")
    assert llm_route.saved() == {} and llm_route.routes(NO_ENV)["translation"] is False
    path.write_text(json.dumps({"api_key": "bad\nkey", "api_url": "file:///etc/passwd", "model": ["x"],
                                "jobs": {"translation": "cloud", "transcription": "cloud", "recommendations": "maybe"}}))
    assert llm_route.saved() == {"jobs": {"translation": "cloud"}}
    assert llm_route.routes(NO_ENV) == {"recommendations": False, "translation": False}
    path.write_text(json.dumps(["api_key", KEY]))
    assert llm_route.saved() == {}


def test_the_stamp_changes_with_the_file(data_dir):
    assert llm_route.stamp() is None
    llm_route.save({"api_key": KEY}, NO_ENV)
    first = llm_route.stamp()
    assert first is not None
    llm_route.save({"api_key": KEY, "model": "another/model"}, NO_ENV)
    assert llm_route.stamp() != first


def _export(job, header, data_dir):
    env = {**os.environ, "DATA_DIR": str(data_dir), "PYTHONUTF8": "1"}
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "llm_route.py"), "export", job, str(header)],
                          capture_output=True, text=True, env=env)


def test_export_gives_the_script_the_route_and_keeps_the_key_in_a_file(data_dir, tmp_path):
    llm_route.save({"api_url": "https://api.example.test/v1", "model": "vendor/model", "api_key": KEY,
                    "jobs": {"translation": "cloud", "recommendations": "local"}}, NO_ENV)
    header = tmp_path / "auth"
    done = _export("translation", header, data_dir)
    assert done.returncode == 0
    assert done.stdout.splitlines() == ["cloud", "https://api.example.test/v1", "vendor/model", "api.example.test"]
    assert KEY not in done.stdout + done.stderr
    assert header.read_text() == f"Authorization: Bearer {KEY}\n"
    if os.name == "posix":
        assert stat.S_IMODE(header.stat().st_mode) == 0o600

    header.unlink()
    done = _export("recommendations", header, data_dir)
    assert done.returncode == 0 and done.stdout.splitlines()[0] == "local"
    assert not header.exists()


def test_export_refuses_a_job_it_does_not_know(data_dir, tmp_path):
    assert _export("transcription", tmp_path / "auth", data_dir).returncode == 2


@pytest.mark.skipif(os.name != "posix", reason="needs symbolic links")
def test_export_does_not_write_the_key_through_a_link(data_dir, tmp_path):
    llm_route.save({"api_key": KEY, "jobs": {"translation": "cloud"}}, NO_ENV)
    target = tmp_path / "elsewhere"
    target.write_text("untouched")
    link = tmp_path / "auth"
    link.symlink_to(target)
    assert _export("translation", link, data_dir).returncode == 1
    assert target.read_text() == "untouched"


def test_show_prints_the_settings_without_the_key(data_dir):
    llm_route.save({"api_key": KEY}, NO_ENV)
    env = {**os.environ, "DATA_DIR": str(data_dir)}
    env.pop("LLM_API_KEY", None)
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "llm_route.py"), "show"],
                          capture_output=True, text=True, env=env)
    assert done.returncode == 0 and KEY not in done.stdout
    assert json.loads(done.stdout)["key_set"] is True
