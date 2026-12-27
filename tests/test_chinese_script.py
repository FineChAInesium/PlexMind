"""Traditional or Simplified: which script a Chinese subtitle is written in,
and putting a file into it. All text here is made up for the tests."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "chinese_script.py"

spec = importlib.util.spec_from_file_location("chinese_script", SCRIPT)
cs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cs)

needs_converter = pytest.mark.skipif(importlib.util.find_spec("opencc") is None,
                                     reason="opencc-python-reimplemented is not installed")


def env(tmp_path, **extra):
    base = {"DATA_DIR": str(tmp_path), "TARGET_LANGUAGES": "zh,es-MX"}
    base.update(extra)
    return patch.dict(os.environ, base, clear=False)


def save(tmp_path, **settings):
    (tmp_path / "translation_settings.json").write_text(json.dumps(settings), encoding="utf-8")


# --- which script -------------------------------------------------------------

def test_chinese_is_traditional_until_someone_chooses(tmp_path):
    with env(tmp_path):
        os.environ.pop("CHINESE_SCRIPT", None)
        assert cs.script_for("zh") == "traditional"
        save(tmp_path, chinese_script="simplified")
        assert cs.script_for("zh") == "simplified"
        save(tmp_path, chinese_script="traditional", target_languages=["zh"])
        assert cs.script_for("zh") == "traditional"


def test_the_dashboard_choice_counts_only_while_chinese_is_a_translation_language(tmp_path):
    with env(tmp_path, TARGET_LANGUAGES="es-MX"):
        os.environ.pop("CHINESE_SCRIPT", None)
        save(tmp_path, chinese_script="simplified")
        assert cs.script_for("zh") == ""                 # nobody translates into Chinese: text is left as written
        save(tmp_path, chinese_script="simplified", target_languages=["fr", "zh"])
        assert cs.script_for("zh") == "simplified"
        save(tmp_path, chinese_script="simplified", target_languages=["fr"])
        assert cs.script_for("zh") == ""


def test_the_server_setting_is_the_default_and_works_without_a_chinese_translation(tmp_path):
    with env(tmp_path, CHINESE_SCRIPT="simplified"):
        assert cs.script_for("zh") == "simplified"
        save(tmp_path, chinese_script="traditional")
        assert cs.script_for("zh") == "traditional"      # the dashboard's choice wins
    with env(tmp_path, TARGET_LANGUAGES="es-MX", CHINESE_SCRIPT="Traditional"):
        assert cs.script_for("zh") == "traditional"
    with env(tmp_path, TARGET_LANGUAGES="es-MX", CHINESE_SCRIPT="klingon"):
        assert cs.script_for("zh") == ""


def test_a_code_that_names_its_script_keeps_it(tmp_path):
    with env(tmp_path):
        save(tmp_path, chinese_script="simplified")
        for tag in ("zh-TW", "zh-HK", "zh-Hant", "zh-MO"):
            assert cs.script_for(tag) == "traditional"
        save(tmp_path, chinese_script="traditional")
        for tag in ("zh-CN", "zh-SG", "zh-Hans"):
            assert cs.script_for(tag) == "simplified"
        assert cs.script_for("zh-Latn") == ""
        for other in ("en", "es-MX", "ja", ""):
            assert cs.script_for(other) == ""


def test_a_cantonese_transcript_is_written_in_the_characters_chosen_for_chinese(tmp_path):
    with env(tmp_path):
        os.environ.pop("CHINESE_SCRIPT", None)
        assert cs.script_for("yue") == "traditional"
        save(tmp_path, chinese_script="simplified")
        assert cs.script_for("yue") == "simplified" and cs.script_for("YUE") == "simplified"
    with env(tmp_path, TARGET_LANGUAGES="es-MX"):
        os.environ.pop("CHINESE_SCRIPT", None)
        save(tmp_path, chinese_script="simplified")
        assert cs.script_for("yue") == ""                # nobody chose: left as the speech model wrote it


def test_a_damaged_settings_file_is_read_as_no_choice(tmp_path):
    with env(tmp_path):
        os.environ.pop("CHINESE_SCRIPT", None)
        (tmp_path / "translation_settings.json").write_text("{not json", encoding="utf-8")
        assert cs.script_for("zh") == "traditional"
        save(tmp_path, chinese_script="sideways")
        assert cs.script_for("zh") == "traditional"


def test_the_command_prints_the_script_or_nothing(tmp_path):
    run = lambda lang, **extra: subprocess.run(                      # noqa: E731
        [sys.executable, str(SCRIPT), "which", lang], capture_output=True, text=True,
        env={**os.environ, "DATA_DIR": str(tmp_path), "TARGET_LANGUAGES": "zh", "PYTHONUTF8": "1", **extra})
    assert run("zh", CHINESE_SCRIPT="").stdout.strip() == "traditional"
    assert run("zh", CHINESE_SCRIPT="simplified").stdout.strip() == "simplified"
    assert run("es-MX").stdout.strip() == "" and run("es-MX").returncode == 0


# --- putting a file into a script ---------------------------------------------

SIMPLIFIED = (
    "1\n00:00:01,000 --> 00:00:02,500\n这是什么时候的事？\n\n"
    "2\n00:00:03,000 --> 00:00:04,000\n<i>里面</i>\n\n"
    "3\n00:00:05,000 --> 00:00:07,000\n{\\an8}我们明天再说吧\n好\n\n"
)


@needs_converter
def test_a_simplified_transcript_becomes_traditional_and_nothing_else_moves():
    made, changed = cs.convert_srt(SIMPLIFIED, "traditional")
    assert changed == 3
    assert "這是什麼時候的事？" in made and "<i>裡面</i>" in made and "{\\an8}我們明天再說吧\n好\n" in made
    strip = lambda text: [line for line in text.splitlines() if "-->" in line or line.strip().isdigit()]   # noqa: E731
    assert strip(made) == strip(SIMPLIFIED)
    assert len(made.splitlines()) == len(SIMPLIFIED.splitlines())
    # Doing it again changes nothing.
    assert cs.convert_srt(made, "traditional") == (made, 0)


@needs_converter
def test_a_traditional_translation_with_one_slip_has_only_that_cue_mended():
    # Characters both scripts use (a surname, "queen", "kilometre") must not be
    # guessed at in cues that are already right.
    text = (
        "1\n00:00:01,000 --> 00:00:02,000\n于先生說皇后走了三公里。\n\n"
        "2\n00:00:03,000 --> 00:00:04,000\n这個不行。\n\n"
        "3\n00:00:05,000 --> 00:00:06,000\n好，里面干什麼？\n\n"
    )
    made, changed = cs.convert_srt(text, "traditional")
    assert changed == 1
    assert "于先生說皇后走了三公里。" in made
    assert "這個不行。" in made
    assert "好，里面干什麼？" in made            # no Simplified-only character: left as the model wrote it


@needs_converter
def test_everyday_traditional_characters_are_not_taken_for_simplified():
    # The character table alone would call these Simplified (it knows older
    # forms of them); a correct Traditional line holding one, next to a
    # surname both scripts share, must not be converted because of it.
    _, simplified_only, traditional_only = cs._tools("traditional")
    for ch in "床群峰痴秘":
        assert ch not in simplified_only, ch
    for ch in "这说们个来":
        assert ch in simplified_only, ch
    for ch in "這說們個來裡":
        assert ch in traditional_only, ch
    text = (
        "1\n00:00:01,000 --> 00:00:02,000\n于先生在床上等一群人。\n\n"
        "2\n00:00:03,000 --> 00:00:04,000\n這個祕密說來話長。\n\n"
    )
    assert cs.convert_srt(text, "traditional") == (text, 0)


@needs_converter
def test_simplified_is_a_choice_too():
    text = "1\n00:00:01,000 --> 00:00:02,000\n這是什麼時候的事？\n\n2\n00:00:03,000 --> 00:00:04,000\n我們著急。\n\n"
    made, changed = cs.convert_srt(text, "simplified")
    assert changed == 2
    assert "这是什么时候的事？" in made and "我们着急。" in made
    assert cs.convert_srt(made, "simplified") == (made, 0)


@needs_converter
def test_other_languages_in_the_file_are_left_alone():
    text = "1\n00:00:01,000 --> 00:00:02,000\nHello there.\n\n2\n00:00:03,000 --> 00:00:04,000\n¿Qué pasa?\n\n"
    assert cs.convert_srt(text, "traditional") == (text, 0)
    assert cs.convert_srt("", "traditional") == ("", 0)


@needs_converter
def test_windows_line_ends_and_a_missing_last_blank_line_survive():
    text = "1\r\n00:00:01,000 --> 00:00:02,000\r\n这是什么\r\n\r\n2\r\n00:00:03,000 --> 00:00:04,000\r\n我们走"
    made, changed = cs.convert_srt(text, "traditional")
    assert changed == 2
    assert made == "1\r\n00:00:01,000 --> 00:00:02,000\r\n這是什麼\r\n\r\n2\r\n00:00:03,000 --> 00:00:04,000\r\n我們走"


@needs_converter
def test_the_file_is_rewritten_in_place_and_keeps_its_mode(tmp_path):
    path = tmp_path / "Show.zh.srt"
    path.write_text(SIMPLIFIED, encoding="utf-8")
    os.chmod(path, 0o640)
    mode = path.stat().st_mode
    done = subprocess.run([sys.executable, str(SCRIPT), "convert", str(path), "traditional"],
                          capture_output=True, text=True, env={**os.environ, "PYTHONUTF8": "1"})
    assert done.returncode == 0 and done.stdout.strip() == "3"
    assert "這是什麼時候的事？" in path.read_text(encoding="utf-8")
    assert path.stat().st_mode == mode
    assert [p.name for p in tmp_path.iterdir()] == ["Show.zh.srt"]     # no temp file left behind
    again = subprocess.run([sys.executable, str(SCRIPT), "convert", str(path), "traditional"],
                           capture_output=True, text=True, env={**os.environ, "PYTHONUTF8": "1"})
    assert again.stdout.strip() == "0"


def test_without_the_converter_the_file_is_untouched_and_the_caller_is_told(tmp_path):
    path = tmp_path / "Show.zh.srt"
    path.write_text(SIMPLIFIED, encoding="utf-8")
    with patch.object(cs, "_tools", side_effect=cs.NoConverter("ModuleNotFoundError: opencc")):
        assert cs.main(["chinese_script.py", "convert", str(path), "traditional"]) == 3
    assert path.read_text(encoding="utf-8") == SIMPLIFIED
    assert cs.main(["chinese_script.py", "convert", str(tmp_path / "missing.srt"), "traditional"]) in (2, 3)
    assert cs.main(["chinese_script.py", "convert", str(path), "sideways"]) == 2


def test_the_converter_is_a_listed_dependency():
    wanted = (ROOT / "plexmind" / "requirements.txt").read_text(encoding="utf-8")
    assert "opencc-python-reimplemented==" in wanted


# --- the places that ask a model for Chinese ----------------------------------

def _case(function: str, lang: str) -> str:
    script = (ROOT / "scripts" / "translate.sh").read_text(encoding="utf-8")
    body = script.split(f"{function}() {{", 1)[1].split("\n}", 1)[0]
    for line in body.splitlines():
        if line.strip().startswith(f'"{lang}")'):
            return line
    raise AssertionError(f"{function} has no case for {lang}")


def test_every_chinese_prompt_of_translate_sh_has_a_simplified_twin():
    for function in ("get_system_prompt", "get_batch_system_prompt", "show_context_note",
                     "get_user_message", "get_batch_user_message"):
        traditional, simplified = _case(function, "zh"), _case(function, "zh-Hans")
        assert "繁體" not in simplified and "簡體" not in simplified
        if function != "show_context_note":
            assert "繁體中文" in traditional and "简体中文" in simplified
        # The same instruction, sentence for sentence.
        assert traditional.count("。") == simplified.count("。") and traditional.count("%s") == simplified.count("%s")


@needs_converter
def test_the_simplified_prompts_hold_no_traditional_characters_and_the_other_way_round():
    _, simplified_only, traditional_only = cs._tools("traditional")
    for function in ("get_system_prompt", "get_batch_system_prompt", "show_context_note",
                     "get_user_message", "get_batch_user_message"):
        assert not [ch for ch in _case(function, "zh-Hans") if ch in traditional_only], function
        assert not [ch for ch in _case(function, "zh") if ch in simplified_only], function


def test_the_agent_is_asked_for_the_chosen_characters():
    sys.path.insert(0, str(ROOT / "scripts"))
    import agent_task
    before = agent_task.task_text("A Film", "zh", 2, "", "en")
    assert "Traditional Chinese" in before
    # Worded as zh always was, so a task that is already with the agent is still known.
    assert agent_task.task_text("A Film", "zh", 2, "", "en", "traditional") == before
    simplified = agent_task.task_text("A Film", "zh", 2, "", "en", "simplified")
    assert "into Simplified Chinese" in simplified and "Write Simplified Chinese characters" in simplified
    assert "Traditional" not in simplified
    # Codes that name their characters, and other languages, are not affected.
    assert "Traditional Chinese" in agent_task.task_text("A Film", "zh-TW", 2, "", "en", "simplified")
    assert "Simplified Chinese" in agent_task.task_text("A Film", "zh-CN", 2, "", "en", "traditional")
    assert agent_task.task_text("A Film", "es-MX", 2, "", "en", "simplified") == agent_task.task_text("A Film", "es-MX", 2, "", "en")


def test_the_switch_is_on_the_translate_page_and_hidden_until_chinese_is_a_language():
    page = (ROOT / "plexmind" / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert '<div id="zh-script-row" class="hidden">' in page
    assert "classList.toggle('hidden', !(SAVED_TARGETS || []).includes('zh'))" in page
    start = page.index('<section id="page-translation"') if '<section id="page-translation"' in page else page.index('id="target-langs"')
    assert page.index('id="zh-script"') > start
    assert "body: JSON.stringify({ chinese_script: script })" in page


def test_both_jobs_put_chinese_into_the_chosen_characters():
    translate = (ROOT / "scripts" / "translate.sh").read_text(encoding="utf-8")
    transcribe = (ROOT / "scripts" / "transcribe.sh").read_text(encoding="utf-8")
    assert 'chinese_script_pass "$TEMP_FINAL_FILE" "$ZH_SCRIPT"' in translate
    # Before the file is published, so nothing half-converted is ever in the library.
    assert translate.index('chinese_script_pass "$TEMP_FINAL_FILE"') < translate.index('translation_redo.py" keep "$FINAL_OUTPUT_FILE"')
    assert 'chinese_script_pass "$TEMP_OUTPUT_FILE" "$(chinese_script_of "$OUTPUT_LANG")"' in transcribe
    assert transcribe.index('chinese_script_pass "$TEMP_OUTPUT_FILE"') < transcribe.index('mv "${TEMP_OUTPUT_FILE}" "${FINAL_OUTPUT_FILE}"')
    assert 'chinese_script_pass "${FOREIGN_SRT}" "$(chinese_script_of "$FOREIGN_LANG_CODE")"' in transcribe
