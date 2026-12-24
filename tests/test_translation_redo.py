"""Which older translations the agent makes again (scripts/translation_redo.py)."""
import json
import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import llm_route  # noqa: E402
import translation_redo as redo  # noqa: E402


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    for name in ("TRANSLATION_REDO_KEEP_DIR", "AGENT_REDO_MARGIN_PCT", "WATERMARK_SEARCH", "WATERMARK_TEXT"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "data").mkdir()
    return tmp_path / "data"


def srt(path: Path, starts, text="Line", watermark=False) -> str:
    """A subtitle with a cue at each of STARTS (seconds)."""
    blocks = []
    if watermark:
        blocks.append("1\n00:00:00,000 --> 00:00:05,000\n{\\an8}<i>Brought to you by PlexMind</i>")
    for number, start in enumerate(starts, len(blocks) + 1):
        stamp = f"{start // 3600:02d}:{start % 3600 // 60:02d}:{start % 60:02d}"
        blocks.append(f"{number}\n{stamp},250 --> {stamp},900\n{text} {number}")
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    return str(path)


STARTS = list(range(10, 610, 6))  # 100 cues


# --- whose translation is it -------------------------------------------------

def test_a_translation_with_its_sources_timings_is_a_machines(tmp_path):
    source = srt(tmp_path / "a.en.srt", STARTS, watermark=True)
    translation = srt(tmp_path / "a.zh.srt", STARTS, "行", watermark=True)
    assert redo.follows(source, translation)
    assert redo.why_not(source, translation) == ""


def test_a_few_cues_a_repair_moved_do_not_change_that(tmp_path):
    source = srt(tmp_path / "a.en.srt", STARTS)
    assert redo.follows(source, srt(tmp_path / "a.zh.srt", STARTS[:95] + [2000, 2001, 2002, 2003, 2004], "行"))


def test_a_source_cleaned_after_it_was_translated_still_counts(tmp_path):
    # The translation has the cues a later clean-up removed from the source.
    source = srt(tmp_path / "a.en.srt", STARTS[:85])
    assert redo.follows(source, srt(tmp_path / "a.zh.srt", STARTS, "行"))
    # Not when the source is a small part of it: that is another subtitle.
    assert not redo.follows(srt(tmp_path / "b.en.srt", STARTS[:60]), srt(tmp_path / "b.zh.srt", STARTS, "行"))


def test_a_subtitle_people_made_is_left_alone(tmp_path, data_dir):
    source = srt(tmp_path / "a.en.srt", STARTS)
    theirs = srt(tmp_path / "a.zh.srt", [start + 2 for start in STARTS[:97]], "行")
    assert not redo.follows(source, theirs)
    assert redo.why_not(source, theirs) == redo.NOT_FOLLOWING
    # The look is remembered, so the next run does not need the source again.
    assert redo.settled(theirs) == redo.NOT_FOLLOWING
    # Until the file changes: then it is looked at afresh.
    srt(Path(theirs), STARTS, "行")
    os.utime(theirs, (time.time() + 5, time.time() + 5))
    assert redo.settled(theirs) == ""
    assert redo.why_not(source, theirs) == ""


def test_a_translation_missing_many_of_the_sources_cues_is_left_alone(tmp_path):
    source = srt(tmp_path / "a.en.srt", STARTS)
    assert not redo.follows(source, srt(tmp_path / "a.zh.srt", STARTS[:80], "行"))


def test_too_few_cues_say_nothing(tmp_path):
    assert not redo.follows(srt(tmp_path / "a.en.srt", STARTS[:4]), srt(tmp_path / "a.zh.srt", STARTS[:4], "行"))


def test_the_watermark_cue_proves_nothing(tmp_path):
    # Stamped on a subtitle people made: still theirs.
    source = srt(tmp_path / "a.en.srt", STARTS, watermark=True)
    assert not redo.follows(source, srt(tmp_path / "a.zh.srt", [start + 3 for start in STARTS], "行", watermark=True))
    # Missing from a translation: still a translation.
    assert redo.follows(source, srt(tmp_path / "b.zh.srt", STARTS, "行"))


def test_a_file_that_is_not_there_is_not_wanted(tmp_path):
    source = srt(tmp_path / "a.en.srt", STARTS)
    assert "not there" in redo.why_not(source, str(tmp_path / "a.zh.srt"))
    assert "not there" in redo.why_not(str(tmp_path / "gone.en.srt"), source)


# --- the record --------------------------------------------------------------

def test_what_the_agent_or_a_cloud_model_made_is_not_made_again(tmp_path, data_dir):
    source = srt(tmp_path / "a.en.srt", STARTS)
    translation = srt(tmp_path / "a.zh.srt", STARTS, "行")
    redo.record(translation, "local", "gemma")
    assert redo.settled(translation) == "" and redo.why_not(source, translation) == ""
    redo.record(translation, "agent", "gemini-4-neon-medium")
    assert redo.made_by(translation)["model"] == "gemini-4-neon-medium"
    assert redo.why_not(source, translation) == "already made by the agent"
    redo.record(translation, "cloud", "some/model")
    assert redo.settled(translation) == "already made by a cloud model"
    # The last line for a file counts: the local model made it anew.
    redo.record(translation, "local")
    assert redo.why_not(source, translation) == ""
    lines = (data_dir / "translation_made.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 4 and json.loads(lines[1])["by"] == "agent"


def test_a_local_translation_is_still_known_after_its_source_is_replaced(tmp_path, data_dir):
    translation = srt(tmp_path / "a.zh.srt", STARTS, "行")
    redo.record(translation, "local", "gemma")
    assert redo.made_by(translation)["stamp"] == redo.stamp(translation)
    # A better source arrives, with other timings: the translation no longer follows it.
    source = srt(tmp_path / "a.en.srt", [start + 2 for start in STARTS[:97]])
    assert not redo.follows(source, translation)
    assert redo.why_not(source, translation) == ""
    # Once the agent has made it again it is settled.
    redo.record(translation, "agent", "gemini-4-neon-medium")
    assert redo.why_not(source, translation) == "already made by the agent"


def test_the_record_speaks_only_for_the_file_it_was_written_for(tmp_path, data_dir):
    translation = srt(tmp_path / "a.zh.srt", STARTS, "行")
    redo.record(translation, "local", "gemma")
    source = srt(tmp_path / "a.en.srt", [start + 2 for start in STARTS[:97]])
    # People put their own subtitle in its place: the line is about another file.
    srt(Path(translation), [start + 3 for start in STARTS[:90]], "人")
    os.utime(translation, (time.time() + 5, time.time() + 5))
    assert not redo.known_local(translation)
    assert redo.why_not(source, translation) == redo.NOT_FOLLOWING


def test_a_line_without_size_and_time_proves_nothing_by_itself(tmp_path, data_dir):
    # What 1.0.17 wrote for a local translation.
    translation = srt(tmp_path / "a.zh.srt", STARTS, "行")
    (data_dir / "translation_made.jsonl").write_text(
        json.dumps({"file": translation, "by": "local", "at": 1}) + "\n", encoding="utf-8")
    assert not redo.known_local(translation)
    assert redo.why_not(srt(tmp_path / "a.en.srt", [start + 2 for start in STARTS[:97]]), translation) == redo.NOT_FOLLOWING
    # Such a line changes nothing for a translation whose source is still there.
    other = srt(tmp_path / "b.zh.srt", STARTS, "行")
    with open(data_dir / "translation_made.jsonl", "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"file": other, "by": "local", "at": 1}) + "\n")
    assert redo.why_not(srt(tmp_path / "b.en.srt", STARTS), other) == ""


def test_a_translation_said_to_be_plexminds_own_is_made_again(tmp_path, data_dir, capsys):
    source = srt(tmp_path / "a.en.srt", [start + 2 for start in STARTS[:97]])
    translation = srt(tmp_path / "a.zh.srt", STARTS, "行")
    assert redo.why_not(source, translation) == redo.NOT_FOLLOWING
    assert redo.settled(translation) == redo.NOT_FOLLOWING
    assert redo.main(["translation_redo.py", "again", translation]) == 0
    assert "noted" in capsys.readouterr().out
    entry = redo.made_by(translation)
    assert entry["by"] == "local" and "own" in entry["note"] and "model" not in entry
    assert redo.settled(translation) == "" and redo.why_not(source, translation) == ""
    # Not a file that is not there, nor one too short to be a translation.
    short = srt(tmp_path / "b.zh.srt", STARTS[:3], "行")
    assert redo.main(["translation_redo.py", "again", str(tmp_path / "gone.zh.srt"), short]) == 1
    out = capsys.readouterr().out
    assert "cannot be read" in out and "not a subtitle with enough cues" in out
    assert redo.made_by(short) is None


def test_the_record_is_read_past_damage_and_other_files(tmp_path, data_dir):
    translation = str(tmp_path / "a.zh.srt")
    redo.record(str(tmp_path / "b.zh.srt"), "agent")
    redo.record(translation, "agent")
    with open(data_dir / "translation_made.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"file": "' + translation.replace("\\", "\\\\") + '", "by": "loc\n[1, 2]\n"text"\n')
        handle.write(json.dumps({"file": translation, "by": "someone"}) + "\n")
    assert redo.made_by(translation)["by"] == "agent"
    assert redo.made_by(str(tmp_path / "never.zh.srt")) is None


def test_no_record_means_nothing_is_known(tmp_path):
    assert redo.made_by(str(tmp_path / "a.zh.srt")) is None
    assert redo.settled(str(tmp_path / "a.zh.srt")) == ""


def test_only_a_maker_can_be_recorded(tmp_path, data_dir, capsys):
    with pytest.raises(ValueError):
        redo.record(str(tmp_path / "a.zh.srt"), "me")
    # "Left alone" is the helper's own note, not something a caller records.
    assert redo.main(["translation_redo.py", "record", str(tmp_path / "a.zh.srt"), "other"]) == 1
    assert not (data_dir / "translation_made.jsonl").exists()
    capsys.readouterr()


# --- the copy kept -----------------------------------------------------------

def test_the_translation_replaced_is_copied_aside(tmp_path, data_dir):
    first = tmp_path / "Show" / "Season 01"
    second = tmp_path / "Other" / "Season 01"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    one = srt(first / "E01.zh.srt", STARTS, "行")
    two = srt(second / "E01.zh.srt", STARTS[:50], "另")
    kept_one, kept_two = redo.keep(one), redo.keep(two)
    assert kept_one != kept_two  # same name, different folders
    assert kept_one.parent == data_dir / "quarantine" / "translation-redo" / time.strftime("%Y-%m-%d")
    assert kept_one.read_bytes() == Path(one).read_bytes() and kept_two.read_bytes() == Path(two).read_bytes()
    assert Path(one).exists()  # a copy: the caller replaces the file itself
    # Kept twice on one day: neither copy is written over.
    Path(one).write_text("changed", encoding="utf-8")
    again = redo.keep(one)
    assert again != kept_one and again.read_text(encoding="utf-8") == "changed" and kept_one.stat().st_size > 100
    log = (data_dir / "quarantine" / "translation-redo" / "kept.log").read_text(encoding="utf-8").splitlines()
    assert len(log) == 3 and log[0].split("\t")[1:] == [one, str(kept_one)]


def test_keeping_a_file_that_is_gone_fails(tmp_path, capsys):
    assert redo.main(["translation_redo.py", "keep", str(tmp_path / "gone.zh.srt")]) == 1
    assert "FileNotFoundError" in capsys.readouterr().out


# --- room in the allowance ---------------------------------------------------

def status(*left, present=True):
    """An agent with these (group, window, % left) allowances."""
    return {"present": present, "allowance": [{"group": group, "window": window, "remaining_pct": pct, "resets": ""}
                                              for group, window, pct in left]}


SETTINGS = {"model": "gemini-4-neon-medium", "reserve_pct": 25, "redo": "next_up"}


def test_redoing_needs_more_room_than_a_new_translation():
    roomy = status(("Gemini Models", "weekly", 98), ("Gemini Models", "5h", 45))
    assert redo.short_of_budget(roomy, SETTINGS) == ""
    tight = status(("Gemini Models", "weekly", 98), ("Gemini Models", "5h", 44))
    assert redo.short_of_budget(tight, SETTINGS) == \
        "44% of the 5h allowance is left; redoing waits until 45% is, so new episodes come first"
    # The agent itself would still take a new episode at 44%: only the redo waits.
    assert 44 >= SETTINGS["reserve_pct"]


def test_the_other_model_family_does_not_count():
    mixed = status(("Gemini Models", "5h", 90), ("Claude and GPT Models", "5h", 3))
    assert redo.short_of_budget(mixed, SETTINGS) == ""
    assert "3% of the 5h allowance" in redo.short_of_budget(mixed, {**SETTINGS, "model": "claude-something"})


def test_an_unknown_allowance_means_no_redoing():
    assert redo.short_of_budget(status(), SETTINGS) == "the agent's allowance is not known"
    gone = status(("Gemini Models", "5h", 90), present=False)
    assert redo.short_of_budget(gone, SETTINGS) == "the agent's allowance is not known"


def test_the_margin_can_be_set(monkeypatch):
    at_40 = status(("Gemini Models", "5h", 40))
    assert redo.short_of_budget(at_40, SETTINGS) != ""
    monkeypatch.setenv("AGENT_REDO_MARGIN_PCT", "10")
    assert redo.short_of_budget(at_40, SETTINGS) == ""
    monkeypatch.setenv("AGENT_REDO_MARGIN_PCT", "nonsense")
    assert redo.margin() == redo.DEFAULT_MARGIN
    monkeypatch.setenv("AGENT_REDO_MARGIN_PCT", "500")
    assert redo.margin() == 75
    # A large reserve and margin together never ask for more than everything.
    assert redo.short_of_budget(status(("Gemini Models", "5h", 100)), {**SETTINGS, "reserve_pct": 95}) == ""


def test_the_budget_is_read_from_the_agents_own_status(data_dir, capsys):
    assert redo.main(["translation_redo.py", "budget"]) == 1  # no agent
    assert "not known" in capsys.readouterr().out
    (data_dir / "agent").mkdir()
    (data_dir / "agent" / "status.json").write_text(json.dumps({
        "cli": "1.6.4", "signed_in": True, "state": "idle", "updated": int(time.time()),
        "allowance": [{"group": "Gemini Models", "window": "5h", "remaining_pct": 30, "resets": ""}]}), encoding="utf-8")
    assert redo.main(["translation_redo.py", "budget"]) == 1
    assert "30% of the 5h allowance is left; redoing waits until 45% is" in capsys.readouterr().out
    llm_route.settings_path().write_text(json.dumps({"agent_reserve_pct": 5}), encoding="utf-8")
    assert redo.main(["translation_redo.py", "budget"]) == 0
    assert capsys.readouterr().out == ""


# --- the commands translate.sh runs ------------------------------------------

def test_the_commands_answer_by_exit_code(tmp_path, capsys):
    source = srt(tmp_path / "a.en.srt", STARTS)
    translation = srt(tmp_path / "a.zh.srt", STARTS, "行")
    assert redo.main(["translation_redo.py", "settled", translation]) == 1
    assert redo.main(["translation_redo.py", "wanted", source, translation]) == 0
    assert redo.main(["translation_redo.py", "record", translation, "agent", "a-model"]) == 0
    assert capsys.readouterr().out == ""
    assert redo.main(["translation_redo.py", "wanted", source, translation]) == 1
    assert redo.main(["translation_redo.py", "settled", translation]) == 0
    assert capsys.readouterr().out == "already made by the agent\n" * 2
    assert redo.main(["translation_redo.py", "keep", translation]) == 0
    assert Path(capsys.readouterr().out.strip()).read_bytes() == Path(translation).read_bytes()
    assert redo.main(["translation_redo.py"]) == 2
    assert redo.main(["translation_redo.py", "wanted", source]) == 2