import importlib.util
import json
import os
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import main, model_trial

ROOT = Path(__file__).resolve().parents[1]


def _controller():
    spec = importlib.util.spec_from_file_location("control_server", ROOT / "scripts" / "control_server.py")
    module = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, {"PLEXMIND_CONTROL_TOKEN": "t" * 40}):
        spec.loader.exec_module(module)
    return module


def test_saved_languages_replace_the_server_setting_everywhere(tmp_path):
    env = {"DATA_DIR": str(tmp_path), "TARGET_LANGUAGES": "zh,es-MX", "CHINESE_SCRIPT": "", "FOREIGN_INTO": "", "SOURCE_LANG": ""}
    with patch.dict(os.environ, env), patch.object(main, "_API_KEY", "k"):
        client = TestClient(main.app)
        h = {"X-API-Key": "k"}
        assert client.get("/api/translation/languages", headers=h).json() == {
            "languages": ["zh", "es-MX"], "saved": [], "server_default": ["zh", "es-MX"],
            "chinese_script": "traditional", "foreign_into": "en"}
        saved = client.post("/api/translation/languages", json={"target_languages": " zh "}, headers=h).json()
        assert saved["languages"] == ["zh"] and saved["saved"] == ["zh"]
        # A reload shows the saved choice, not the server default.
        assert client.get("/api/translation/languages", headers=h).json()["languages"] == ["zh"]
        # Scheduled jobs (via the scripts controller) and the Model Trial use it too.
        assert _controller()._configured_target_languages() == ["zh"]
        assert model_trial.target_languages() == ["zh"]
        # Saving it empty goes back to the server setting.
        back = client.post("/api/translation/languages", json={"target_languages": ""}, headers=h).json()
        assert back["languages"] == ["zh", "es-MX"] and not (tmp_path / "translation_settings.json").exists()
        assert _controller()._configured_target_languages() == ["zh", "es-MX"]


def test_invalid_languages_are_refused(tmp_path):
    with patch.dict(os.environ, {"DATA_DIR": str(tmp_path)}), patch.object(main, "_API_KEY", "k"):
        client = TestClient(main.app)
        for bad in ("zh; rm -rf /", "Chinese", ",".join(["fr"] * 11)):
            assert client.post("/api/translation/languages", json={"target_languages": bad},
                               headers={"X-API-Key": "k"}).status_code == 422
        assert not (tmp_path / "translation_settings.json").exists()


def test_a_damaged_settings_file_falls_back_to_the_server_setting(tmp_path):
    (tmp_path / "translation_settings.json").write_text('{"target_languages": ["zh; bad"]}')
    with patch.dict(os.environ, {"DATA_DIR": str(tmp_path), "TARGET_LANGUAGES": "es-MX"}):
        assert _controller()._configured_target_languages() == ["es-MX"]


def test_every_job_the_controller_starts_gets_the_saved_languages():
    source = (ROOT / "scripts" / "control_server.py").read_text(encoding="utf-8")
    start = source.index('if action == "start":')
    assert 'env["TARGET_LANGUAGES"] = ",".join(_saved_target_languages())' in source[start:start + 900]

def test_one_empty_or_odd_line_is_redone_alone_not_the_whole_batch():
    import importlib.util as _u
    from pathlib import Path as _P
    _s = _u.spec_from_file_location("translation_cue", _P(__file__).resolve().parents[1] / "scripts" / "translation_cue.py")
    tc = _u.module_from_spec(_s); _s.loader.exec_module(tc)
    sources = ["The bride will finally have a name for her doubts tonight.", "Thank you, everyone.",
               "So we can all go to the round table happy."]
    # The Traitors (IT) on the server: good lines, the last one came back empty.
    items, reasons = tc.validate_batch(sources, '["新娘今晚終於能為她的疑慮找到一個名字。", "謝謝大家。", ""]', "zh")
    assert items is not None
    assert reasons[0] is None and reasons[1] is None and reasons[2] is not None
    # A real shift (one line far too long next to one far too short) still condemns the batch.
    items, reason = tc.validate_batch([sources[0], "Thank you so much, everyone, for coming back tonight.", "Okay."], '["新娘今晚終於能為她的疑慮找到一個名字。謝謝大家今晚回來，我們都很開心地一起去圓桌會議了，真的非常感謝每一位朋友。", "", "好。"]', "zh")
    assert items is None


# --- Chinese characters: Traditional or Simplified --------------------------

def _chinese_script():
    spec = importlib.util.spec_from_file_location("chinese_script", ROOT / "scripts" / "chinese_script.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_chinese_characters_choice_is_saved_beside_the_languages(tmp_path):
    env = {"DATA_DIR": str(tmp_path), "TARGET_LANGUAGES": "zh,es-MX", "CHINESE_SCRIPT": ""}
    with patch.dict(os.environ, env), patch.object(main, "_API_KEY", "k"):
        client = TestClient(main.app)
        h = {"X-API-Key": "k"}
        url = "/api/translation/languages"
        file = tmp_path / "translation_settings.json"
        saved = client.post(url, json={"chinese_script": "simplified"}, headers=h).json()
        assert saved["chinese_script"] == "simplified"
        assert saved["saved"] == [] and saved["languages"] == ["zh", "es-MX"]      # the languages are not touched
        # Saving the languages keeps the choice, and the other way round.
        both = client.post(url, json={"target_languages": "zh,fr"}, headers=h).json()
        assert both["saved"] == ["zh", "fr"] and both["chinese_script"] == "simplified"
        assert json.loads(file.read_text(encoding="utf-8")) == {
            "target_languages": ["zh", "fr"], "chinese_script": "simplified"}
        again = client.post(url, json={"chinese_script": "traditional"}, headers=h).json()
        assert again["saved"] == ["zh", "fr"] and again["chinese_script"] == "traditional"
        # The jobs read the same file.
        assert _controller()._configured_target_languages() == ["zh", "fr"]
        assert model_trial.target_languages() == ["zh", "fr"]
        assert _chinese_script().script_for("zh") == "traditional"
        # The languages saved empty go back to the server's; the choice stays.
        back = client.post(url, json={"target_languages": ""}, headers=h).json()
        assert back["saved"] == [] and back["languages"] == ["zh", "es-MX"] and back["chinese_script"] == "traditional"
        assert json.loads(file.read_text(encoding="utf-8")) == {"chinese_script": "traditional"}
        assert _controller()._configured_target_languages() == ["zh", "es-MX"]
        # A request that says nothing changes nothing.
        assert client.post(url, json={}, headers=h).json() == back


def test_an_unknown_kind_of_characters_is_refused(tmp_path):
    with patch.dict(os.environ, {"DATA_DIR": str(tmp_path)}), patch.object(main, "_API_KEY", "k"):
        client = TestClient(main.app)
        for bad in ("cantonese", "", "Traditional; rm -rf /", 1):
            assert client.post("/api/translation/languages", json={"chinese_script": bad},
                               headers={"X-API-Key": "k"}).status_code == 422
        assert not (tmp_path / "translation_settings.json").exists()


def test_the_server_setting_is_the_choice_until_the_dashboard_makes_one(tmp_path):
    env = {"DATA_DIR": str(tmp_path), "TARGET_LANGUAGES": "zh", "CHINESE_SCRIPT": "simplified"}
    with patch.dict(os.environ, env), patch.object(main, "_API_KEY", "k"):
        client = TestClient(main.app)
        h = {"X-API-Key": "k"}
        assert client.get("/api/translation/languages", headers=h).json()["chinese_script"] == "simplified"
        assert _chinese_script().script_for("zh") == "simplified"
        chosen = client.post("/api/translation/languages", json={"chinese_script": "traditional"}, headers=h).json()
        assert chosen["chinese_script"] == "traditional"
        assert _chinese_script().script_for("zh") == "traditional"


def test_the_dashboard_and_the_jobs_read_the_choice_the_same_way(tmp_path):
    scripts = _chinese_script()
    for saved in (None, "traditional", "simplified", "sideways"):
        for server in ("", "traditional", "simplified", "sideways"):
            settings = {} if saved is None else {"chinese_script": saved}
            (tmp_path / "translation_settings.json").write_text(json.dumps(settings), encoding="utf-8")
            with patch.dict(os.environ, {"DATA_DIR": str(tmp_path), "TARGET_LANGUAGES": "zh", "CHINESE_SCRIPT": server}):
                assert model_trial.chinese_script() == scripts.script_for("zh"), (saved, server)
