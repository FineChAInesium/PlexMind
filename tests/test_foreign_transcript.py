"""Films and shows in another language (scripts/foreign_transcript.py, and what
the translation job's helpers do with a transcript of one). Every line of
dialogue here is made up for the tests."""
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import main

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def load(name):
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(f"{name}_for_foreign", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ft = load("foreign_transcript")
cue = load("translation_cue")
agent_task = load("agent_task")

JAPANESE = "どこへ行くの？"
KOREAN = "어디 가는 거야?"
RUSSIAN = "Куда ты идёшь сегодня?"


@pytest.fixture
def data(tmp_path, monkeypatch):
    for name in ("FOREIGN_INTO", "SOURCE_LANG", "TARGET_LANGUAGES", "FOREIGN_TRANSCRIPT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "tv").mkdir()
    return tmp_path


def subtitle(folder, name, text="1\n00:00:01,000 --> 00:00:02,000\nA line.\n"):
    path = folder / "tv" / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def settings(folder, **values):
    (folder / "data").mkdir(exist_ok=True)
    (folder / "data" / "translation_settings.json").write_text(json.dumps(values), encoding="utf-8")


# --- the record --------------------------------------------------------------------

def test_a_transcript_is_noted_by_the_language_in_its_name(data):
    japanese = subtitle(data, "Show - S01E01.ja.srt")
    cantonese = subtitle(data, "Film.yue.srt")
    assert ft.note(japanese) == "" and ft.note(cantonese) == ""
    assert ft.noted() == [("yue", cantonese), ("ja", japanese)]
    saved = json.loads((data / "data" / "foreign_transcripts.json").read_text(encoding="utf-8"))
    assert saved["transcripts"][japanese]["lang"] == "ja"
    # Noting it again changes nothing; a file that is gone is no longer listed.
    assert ft.note(japanese) == ""
    os.remove(japanese)
    assert ft.noted() == [("yue", cantonese)]


def test_what_is_not_a_transcript_of_another_language_is_not_noted(data):
    english = subtitle(data, "Show - S01E01.en.srt")
    assert ft.note(english) == ft.NOT_NEEDED
    assert ft.note(subtitle(data, "Show - S01E02.srt")) == "its name does not end in .<language>.srt"
    assert ft.note(str(data / "tv" / "Missing.ja.srt")) == "it is not there"
    assert ft.note(str(data / "tv" / "Odd\tname.ja.srt")) == "its path cannot be written on a line"
    assert ft.noted() == []
    # With subtitles translated from another language, that one is the source.
    with patch.dict(os.environ, {"SOURCE_LANG": "ja"}):
        assert ft.note(subtitle(data, "Show - S01E03.ja.srt")) == ft.NOT_NEEDED
        assert ft.note(english) == ""


def test_the_command_says_what_happened_and_fails_only_on_a_real_problem(data):
    japanese = subtitle(data, "Show - S01E01.ja.srt")
    english = subtitle(data, "Show - S01E01.en.srt")
    env = {**os.environ, "DATA_DIR": str(data / "data"), "PYTHONUTF8": "1"}
    run = lambda *args: subprocess.run([sys.executable, str(SCRIPTS / "foreign_transcript.py"), *args],
                                       capture_output=True, env=env)
    noted = run("note", japanese, english)
    assert noted.returncode == 0
    assert f"{japanese}: noted" in noted.stdout.decode() and "not noted: it is in the language" in noted.stdout.decode()
    assert run("note", str(data / "tv" / "Missing.ja.srt")).returncode == 1
    assert run("list").stdout == f"ja\t{japanese}".encode() + b"\0"
    assert run("gives-way", english).returncode == 0
    assert run("giving-way").stdout == english.encode() + b"\0"
    assert run("replaces", english).returncode == 0 and run("replaces", japanese).returncode == 1
    assert run("into").stdout.decode().strip() == "en"
    shown = run("show").stdout.decode()
    assert "1 transcript(s) of speech in another language are noted" in shown and f"gives way\t{english}" in shown
    assert run("forget", japanese, english).stdout.decode().strip() == "2 note(s) taken back."
    assert run("list").stdout == b"" and run("giving-way").stdout == b""
    assert run("nonsense").returncode == 2


def test_a_subtitle_gives_way_only_while_it_is_the_file_that_was_noted(data):
    old = subtitle(data, "Show - S01E01.en.srt")
    assert not ft.replaces(old)
    assert ft.gives_way(old) == ""
    assert ft.replaces(old) and ft.giving_way() == [old]
    # Anything that writes the file ends it: the new subtitle is never replaced in turn.
    Path(old).write_text("1\n00:00:01,000 --> 00:00:02,000\nA new line, longer.\n", encoding="utf-8")
    assert not ft.replaces(old) and ft.giving_way() == []
    assert ft.gives_way(str(data / "tv" / "Missing.en.srt")).startswith("it could not be noted")
    # A note that stopped counting is dropped when the next one is written.
    other = subtitle(data, "Show - S01E02.en.srt")
    assert ft.gives_way(other) == ""
    assert list(json.loads((data / "data" / "foreign_transcripts.json").read_text(encoding="utf-8"))["gives_way"]) == [other]


def test_a_damaged_record_reads_as_empty_and_is_written_whole(data):
    (data / "data").mkdir()
    (data / "data" / "foreign_transcripts.json").write_text('{"transcripts": [1, 2', encoding="utf-8")
    assert ft.noted() == [] and ft.giving_way() == []
    japanese = subtitle(data, "Show - S01E01.ja.srt")
    assert ft.note(japanese) == ""
    assert ft.noted() == [("ja", japanese)]
    assert not list((data / "data").glob(".foreign_transcripts.json.*"))       # no temporary file left
    assert not (data / "data" / "foreign_transcripts.json.lock").exists()


def test_a_lock_left_by_a_dead_process_does_not_block_for_good(data):
    (data / "data").mkdir()
    lock = data / "data" / "foreign_transcripts.json.lock"
    lock.mkdir()
    old = time.time() - 120
    os.utime(lock, (old, old))
    assert ft.note(subtitle(data, "Show - S01E01.ja.srt")) == ""


# --- which language ----------------------------------------------------------------

def test_the_chosen_language_is_the_saved_one_then_the_servers_then_english(data):
    assert ft.into() == "en"
    with patch.dict(os.environ, {"FOREIGN_INTO": "fr"}):
        assert ft.into() == "fr"
        settings(data, foreign_into="zh")
        assert ft.into() == "zh"
        settings(data, foreign_into="off")
        assert ft.into() == ""
        settings(data, foreign_into="not a language")
        assert ft.into() == "en"
    settings(data, target_languages=["zh"])
    for off in ("off", "0", "OFF", "none"):
        with patch.dict(os.environ, {"FOREIGN_INTO": off}):
            assert ft.into() == ""
    with patch.dict(os.environ, {"SOURCE_LANG": "es"}):
        assert ft.into() == "es"


def test_which_languages_are_made_from_a_transcript(data):
    assert ft.made_in("en") and ft.made_in("zh") and ft.made_in("es") and not ft.made_in("fr")
    settings(data, target_languages=["fr"], foreign_into="off")
    assert not ft.made_in("en") and not ft.made_in("fr")
    assert ft.same_language("zh-TW", "zh") and ft.same_language("cmn", "zh") and ft.same_language("es-MX", "es")
    assert not ft.same_language("yue", "zh") and not ft.same_language("", "en")


# --- the dashboard's choice --------------------------------------------------------

def test_the_choice_is_saved_beside_the_languages(tmp_path):
    env = {"DATA_DIR": str(tmp_path), "TARGET_LANGUAGES": "zh,es-MX", "CHINESE_SCRIPT": "", "FOREIGN_INTO": "", "SOURCE_LANG": ""}
    with patch.dict(os.environ, env), patch.object(main, "_API_KEY", "k"):
        client, h, url = TestClient(main.app), {"X-API-Key": "k"}, "/api/translation/languages"
        file = tmp_path / "translation_settings.json"
        assert client.get(url, headers=h).json()["foreign_into"] == "en"
        saved = client.post(url, json={"foreign_into": "zh"}, headers=h).json()
        assert saved["foreign_into"] == "zh" and saved["saved"] == []            # the languages are not touched
        assert json.loads(file.read_text(encoding="utf-8")) == {"foreign_into": "zh"}
        assert ft.into() == "zh"                                               # the job reads the same file
        both = client.post(url, json={"target_languages": "fr"}, headers=h).json()
        assert both["foreign_into"] == "zh" and both["saved"] == ["fr"]
        assert client.post(url, json={"foreign_into": " Off "}, headers=h).json()["foreign_into"] == "off"
        assert ft.into() == ""
        # Saved empty, it goes back to the server's setting.
        with patch.dict(os.environ, {"FOREIGN_INTO": "fr"}):
            assert client.post(url, json={"foreign_into": ""}, headers=h).json()["foreign_into"] == "fr"
        assert json.loads(file.read_text(encoding="utf-8")) == {"target_languages": ["fr"]}
        for bad in ("English", "en; rm -rf /", "en,zh"):
            assert client.post(url, json={"foreign_into": bad}, headers=h).status_code == 422
        with patch.dict(os.environ, {"FOREIGN_INTO": "off"}):
            assert client.get(url, headers=h).json()["foreign_into"] == "off"


def test_the_page_offers_the_choice():
    page = (ROOT / "plexmind" / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert '<select id="foreign-into"' in page
    assert "body: JSON.stringify({ foreign_into: value })" in page
    assert "paintForeignInto(data.foreign_into);" in page
    assert "option('off', 'Off')" in page


# --- what comes back is checked for the letters of the language --------------------

def foreign(lang):
    return patch.dict(os.environ, {"SOURCE_LANG": lang, "FOREIGN_TRANSCRIPT": "1"})


def test_a_line_must_come_back_in_the_letters_of_the_language_asked_for():
    with foreign("ja"):
        assert cue.validate(JAPANESE, "Where are you going?", "en") is None
        assert cue.validate(JAPANESE, "你要去哪裡？", "zh") is None
        assert cue.validate(JAPANESE, "¿A dónde vas?", "es-MX") is None
        assert cue.validate(JAPANESE, JAPANESE, "en") == "missing_target_script"
        assert cue.validate(JAPANESE, "どこへ、どこへ", "zh") == "missing_target_script"
        # Chinese characters alone do not make a Japanese line Chinese.
        assert cue.validate(JAPANESE, "どこへ行くの", "zh") == "source_language_left"
        assert cue.validate("彼の名前は知らないよ。", "彼の名前は知らないよ。", "zh") == "source_language_left"
        assert cue.validate(JAPANESE, "Where どこへ行くの", "en") == "source_language_left"
        assert cue.validate(JAPANESE, "", "en") == "empty_output"
    with foreign("ko"):
        assert cue.validate(KOREAN, "Where are you going?", "en") is None
        assert cue.validate(KOREAN, KOREAN, "en") == "missing_target_script"
        assert cue.validate(KOREAN, "어디 가는 거야", "ja") == "missing_target_script"
    with foreign("ru"):
        assert cue.validate(RUSSIAN, "Where are you going today?", "en") is None
        assert cue.validate(RUSSIAN, RUSSIAN, "en") == "missing_target_script"
    with foreign("zh"):
        assert cue.validate("你要去哪裡？我不知道。", "Where are you going? I do not know.", "en") is None
        assert cue.validate("你要去哪裡？我不知道。", "你要去哪裡？我不知道。", "en") == "missing_target_script"
    with foreign("yue"):
        # The same transcript into English is a translation; into Chinese it is the rewrite.
        assert cue.validate("你喺邊度呀？", "Where are you?", "en") is None
        assert cue.validate("你喺邊度呀？", "你喺邊度呀？", "en") == "missing_target_script"
        assert cue.validate("你喺邊度呀？", "你喺邊度呀？", "zh") is None


def test_names_sounds_and_words_both_languages_share_may_stay():
    with foreign("ja"):
        assert cue.validate("OK!", "OK!", "en") is None                       # nothing Japanese in it
        assert cue.validate("東京。", "東京。", "zh") is None                    # written the same in both
        assert cue.validate("♪ ♪", "♪ ♪", "en") is None
    with foreign("es"):
        assert cue.validate("María Fernanda.", "María Fernanda.", "en") is None
        assert cue.validate("No, no, no.", "No, no, no.", "en") is None
        assert cue.validate("¿A dónde vas con tanta prisa esta noche?", "Where are you going in such a hurry tonight?", "en") is None
        assert cue.validate("¿A dónde vas con tanta prisa esta noche?", "¿A dónde vas con tanta prisa esta noche?", "en") \
            == "substantial_dialogue_unchanged"


def test_lengths_are_judged_by_what_a_line_says_not_by_its_letters():
    long_japanese = "これは私たちの会社の新しい同僚で、今日が初日です。みんな、よろしくお願いします。"
    english = "This is our company's new colleague, and today is the first day. Please look after them."
    with foreign("ja"):
        assert cue.length_misfit(JAPANESE, "Where are you going?", "en") == 0
        assert cue.length_misfit(long_japanese, english, "en") == 0
        assert cue.length_misfit(long_japanese, "這是我們公司的新同事，今天是第一天，請大家多多關照。", "zh") == 0
        assert cue.length_misfit(long_japanese, "Yes.", "en") == -1
        assert cue.length_misfit(JAPANESE, english + " " + english, "en") == 1
        # A whole reply with one line too long next to one too short is a shift.
        items, reason = cue.validate_batch([JAPANESE, long_japanese], json.dumps([english + " " + english, "Yes."]), "en")
        assert items is None and reason == "shifted_or_junk_items"
        items, reasons = cue.validate_batch([JAPANESE, long_japanese], json.dumps(["Where are you going?", english]), "en")
        assert reasons == [None, None]
    # An English source is judged as it always was.
    assert cue.length_misfit("Sir, are you sure about this?", "長官，你確定嗎？", "zh") == 0
    assert cue.validate("Sir, are you sure about this?", "Sir, are you sure about this?", "zh") == "missing_target_script"


def test_the_cantonese_rewrite_is_still_checked_as_before():
    with patch.dict(os.environ, {"SOURCE_LANG": "yue"}):
        assert cue.cantonese_source() and cue.cantonese_source("zh") and not cue.cantonese_source("en")
        assert cue.validate("你喺邊度呀？", "I do not know where he is.", "zh") == "missing_target_script"
        assert cue.validate("你喺邊度呀？", "你在哪裡呀？", "zh") is None
    assert not cue.cantonese_source()


def test_context_lines_do_not_call_a_transcript_english(tmp_path):
    chunk = tmp_path / "chunk.txt"
    chunk.write_text(f"1\n00:00:01,000 --> 00:00:02,000\n{JAPANESE}\n\n", encoding="utf-8")
    with foreign("ja"):
        assert cue.recent_pairs(str(tmp_path / "none"), [cue.read_cue(str(chunk))]) == f"Source: {JAPANESE}"
    assert cue.recent_pairs(str(tmp_path / "none"), [cue.read_cue(str(chunk))]).startswith("English: ")


# --- what the agent is told --------------------------------------------------------

def test_the_agents_task_for_a_transcript_names_both_languages():
    text = agent_task.task_text("Show - S01E01", "en", 12, "", "ja", "", heard=True)
    assert 'Translate the subtitles of "Show - S01E01" from Japanese into English.' in text
    assert "a JSON array of 12 strings. Each string is one subtitle cue in Japanese, as it was heard" in text
    assert "The cues come from speech recognition" in text
    assert "do not leave a line in Japanese" in text
    assert "the way English subtitles write them" in text
    chinese = agent_task.task_text("Film", "zh", 3, "A film about a harbour.", "ko", "simplified", heard=True)
    assert "from Korean into Simplified Chinese" in chinese and "Write Simplified Chinese characters" in chinese
    assert "A film about a harbour." in chinese
    assert "from Chinese into Mexican Spanish" in agent_task.task_text("Film", "es-MX", 3, "", "zh", "", heard=True)
    assert "from Cantonese into English" in agent_task.task_text("Film", "en", 3, "", "yue", "", heard=True)
    # Cantonese into Chinese stays the rewrite, and every other task is worded as before.
    assert "Rewrite the Cantonese subtitles" in agent_task.task_text("Film", "zh", 3, "", "yue", "", heard=True)
    plain = agent_task.task_text("Film", "zh", 3, "", "en", "")
    assert "speech recognition" not in plain and 'Translate the subtitles of "Film" into Traditional Chinese.' in plain


def test_language_names_for_the_prompts():
    assert agent_task.spoken_name("zh") == "Chinese" and agent_task.spoken_name("yue") == "Cantonese"
    assert agent_task.spoken_name("ja") == "Japanese" and agent_task.spoken_name("pt-BR") == "Brazilian Portuguese"
    assert agent_task.spoken_name("xx") == "the language with the code xx"
    assert agent_task.main(["agent_task.py", "spoken", "ko"]) == 0
    assert agent_task.main(["agent_task.py", "name", "zh", "simplified"]) == 0


# --- the scripts use it ------------------------------------------------------------

def test_transcription_notes_what_it_heard_in_another_language():
    transcribe = (SCRIPTS / "transcribe.sh").read_text(encoding="utf-8")
    lib = (SCRIPTS / "lib.sh").read_text(encoding="utf-8")
    note = '[ "$PROCESSING_MODE" != "FOREIGN" ] || note_foreign_transcript "$FINAL_OUTPUT_FILE"'
    assert note in transcribe
    # Only once the transcript is in its place.
    assert transcribe.index('log "SUCCESS: ${FINAL_OUTPUT_FILE}"') < transcribe.index(note)
    assert 'foreign_transcript.py)" note "$1"' in lib
    # One a stopped run left finished is noted when it is promoted.
    assert lib.index('RESUME: Promoted to') < lib.index('note_foreign_transcript "$FINAL_PATH"')


def test_translation_takes_noted_transcripts_and_nothing_else():
    translate = (SCRIPTS / "translate.sh").read_text(encoding="utf-8")
    assert 'foreign_transcript.py" list' in translate and 'foreign_transcript.py" giving-way' in translate
    assert "local -x FOREIGN_TRANSCRIPT=0" in translate
    # The subtitle that gives way is copied aside like a redone translation.
    assert 'if [ "$AGAIN" -eq 1 ] && ! kept=$(python3 "${SCRIPT_DIR}/translation_redo.py" keep "$FINAL_OUTPUT_FILE"' in translate
    assert "printf '%s\\0' \"${!FOREIGN_SOURCES[@]}\"" in translate
