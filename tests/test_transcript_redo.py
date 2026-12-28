"""Older transcripts made again with the speech model in use now (scripts/transcript_redo.py)."""
import importlib.util
import json
import os
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("transcript_redo", ROOT / "scripts" / "transcript_redo.py")
tr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tr)
hf, redo = tr.hf, tr.redo

WATERMARK = "1\n00:00:00,000 --> 00:00:03,000\n{\\an8}<i>Brought to you by PlexMind</i>\n"
OLD = 1_750_000_000                      # June 2025
BEFORE = tr.parse_before("2026-01-01")


def clock(seconds):
    millis = int(round(seconds * 1000))
    return f"{millis // 3_600_000:02d}:{millis // 60_000 % 60:02d}:{millis // 1000 % 60:02d},{millis % 1000:03d}"


def block(number, start, end, text):
    return f"{number}\n{clock(start)} --> {clock(end)}\n{text}\n"


def srt(cues, watermark=True, text="A line of the scene", step=3, length=0.9):
    blocks = [WATERMARK] if watermark else []
    blocks += [block(index + 2, 10 + index * step, 10 + index * step + length, f"{text} {index}.") for index in range(cues)]
    return "\n".join(blocks)


@pytest.fixture
def library(tmp_path, monkeypatch):
    for name in ("TRANSCRIPT_REDO_DIR", "TRANSCRIPT_REDO_TRANSLATIONS", "HUMAN_FIRST_DIR", "HUMAN_FIRST_LANGUAGE",
                 "TRANSCRIPTION_LANGUAGE", "WATERMARK_SEARCH", "TRANSLATION_REDO_KEEP_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "tv").mkdir()
    (tmp_path / "movies").mkdir()
    return tmp_path


def episode(library, name, transcript=None, folder="tv/Show/Season 01", suffix=".en.srt", written=OLD):
    """A video and, with TRANSCRIPT, the subtitle beside it, last written at WRITTEN. Returns the subtitle's path."""
    where = library / folder
    where.mkdir(parents=True, exist_ok=True)
    (where / f"{name}.mkv").write_bytes(b"video")
    path = where / f"{name}{suffix}"
    if transcript is not None:
        path.write_text(transcript, encoding="utf-8")
        if written is not None:
            os.utime(path, (written, written))
    return path


def video_of(transcript):
    return str(transcript.with_name(transcript.name[:-len(".en.srt")] + ".mkv"))


def roots(library):
    return [library / "movies", library / "tv"]


def queue(library, apply=True, before=BEFORE):
    said = []
    return tr.sweep(roots(library), before, apply, out=said.append), said


def item_of(transcript):
    return tr.load_state()["items"][video_of(transcript)]


def kept(library, *parts):
    return library.joinpath("data", "quarantine", "transcript-redo", *parts)


def begin(transcript):
    said = []
    return tr.begin(video_of(transcript), out=said.append), said


def settle(transcript):
    said = []
    return tr.settle(video_of(transcript), out=said.append), said


def made_again(transcript, text):
    """What a transcription run does: the new transcript takes the old one's place."""
    transcript.write_text(text, encoding="utf-8")


# --- which day ---------------------------------------------------------------------

def test_before_is_a_day_or_a_day_and_a_time_in_utc():
    assert tr.parse_before("2026-12-25") == 1_798_156_800
    assert tr.parse_before("2026-12-25T17:41") == 1_798_156_800 + 17 * 3600 + 41 * 60
    assert tr.parse_before("2026-12-25 17:41") == tr.parse_before("2026-12-25T17:41")
    assert tr.parse_before("last week") is None
    assert tr.parse_before("25/12/2026") is None


# --- what is queued ----------------------------------------------------------------

def test_plexminds_own_old_transcripts_are_queued_and_nothing_else(library):
    ours = episode(library, "Show - S01E01", srt(40))
    episode(library, "Show - S01E02", srt(40, watermark=False))                       # no watermark
    episode(library, "Show - S01E03", srt(40, text="<i>A line people wrote</i>"))     # stamped, but people's work
    episode(library, "Show - S01E04", srt(40), written=None)                          # written today
    episode(library, "Show - S01E05", srt(40), suffix=".zh.srt")                      # another language
    count, said = queue(library)
    assert count == 1
    assert list(tr.load_state()["items"]) == [video_of(ours)]
    assert said[0] == f"TRANSCRIPT REDO: queued {ours} (written 2025-06-15)"
    assert "1 transcript(s) of PlexMind's own, last written before 2026-01-01, are queued" in said[1]
    assert "1 not PlexMind's own" in said[1] and "1 with the watermark, but written by people" in said[1]
    assert "1 written since" in said[1]
    assert said[2] == "TRANSCRIPT REDO: 1 wait on the queue in all."


def test_listing_names_them_and_queues_nothing(library):
    ours = episode(library, "Show - S01E01", srt(40))
    count, said = queue(library, apply=False)
    assert count == 1
    assert said[0].startswith(f"TRANSCRIPT REDO: would queue {ours}")
    assert "would be queued" in said[1]
    assert not tr.state_path().exists()


def test_a_transcript_put_back_by_hand_is_not_queued(library):
    ours = episode(library, "Show - S01E01", srt(40))
    state = hf.load_state()
    state["keep"].append(str(ours))
    hf.save_state(state)
    count, said = queue(library)
    assert count == 0 and "1 put back by hand" in said[0]


def test_queueing_twice_adds_nothing(library):
    episode(library, "Show - S01E01", srt(40))
    assert queue(library)[0] == 1
    count, said = queue(library)
    assert count == 0 and "1 already on the queue" in said[0]
    assert len(tr.load_state()["items"]) == 1


def test_the_worst_come_first_then_the_oldest(library):
    fine_new = episode(library, "Show - S01E01", srt(40), written=OLD + 500)
    fine_old = episode(library, "Show - S01E02", srt(40), written=OLD)
    held = episode(library, "Show - S01E03", srt(10, length=12, step=15, text="Okay"))
    repeats = episode(library, "Show - S01E04", srt(30) + "\n" + "\n".join(
        block(100 + index, 200 + index * 3, 201 + index * 3, "Thank you for watching.") for index in range(6)))
    hole = episode(library, "Show - S01E05", srt(20) + "\n" + block(90, 900, 901, "A line after a long silence."))
    letters = episode(library, "Show - S01E06", srt(40, text="\u4e00\u53e5\u5c0f\u8bf4\u91cc\u7684\u53f0\u8bcd"))
    count, said = queue(library)
    assert count == 6
    order = [item["transcript"] for _video, item in tr.lined_up(tr.load_state())]
    assert order == [str(path) for path in (letters, hole, repeats, held, fine_old, fine_new)]
    assert "not in the letters of its language" in said[0]
    assert "13 minutes with no lines" in said[1]
    assert "6 lines that repeat" in said[2]
    assert "10 short lines held over 8 seconds" in said[3]


def test_english_with_the_accents_of_another_language_is_not_english():
    spanish = tr.cues(srt(40, text="Ma\u00f1ana ser\u00e1 otro d\u00eda, coraz\u00f3n m\u00edo"))
    english = tr.cues(srt(38) + "\n" + block(900, 500, 501, "Beyonc\u00e9 sang at the caf\u00e9."))      # a name, a loan word
    assert tr.other_language(spanish, "en") and tr.defects(spanish, "en")[1] == ["not in the letters of its language"]
    assert not tr.other_language(english, "en")
    assert not tr.other_language(spanish, "es")          # Spanish is written that way
    assert tr.other_language(tr.cues(srt(40, text="\u041f\u0440\u0438\u0432\u0435\u0442, \u043a\u0430\u043a \u0434\u0435\u043b\u0430")), "es")
    assert not tr.other_language(tr.cues(srt(40, text="\u4e00\u53e5\u53f0\u8bcd")), "zh")   # no verdict for other alphabets
    assert not tr.other_language([], "en")


def test_next_gives_the_videos_in_order_up_to_the_limit(library, capfdbinary):
    first = episode(library, "Show - S01E01", srt(40), written=OLD)
    episode(library, "Show - S01E02", srt(40), written=OLD + 10)
    queue(library)
    assert tr.main(["transcript_redo.py", "next", "1"]) == 0
    out, err = capfdbinary.readouterr()
    assert out == os.fsencode(video_of(first)) + b"\0"
    assert err.startswith(b"2 older transcript(s) wait to be made again; 1 of them in this run")
    assert tr.main(["transcript_redo.py", "next", "0"]) == 0
    assert capfdbinary.readouterr().out == b""


def test_nothing_waiting_says_nothing(library, capfdbinary):
    assert tr.main(["transcript_redo.py", "next", "5"]) == 0
    assert capfdbinary.readouterr() == (b"", b"")


# --- before the video is transcribed -----------------------------------------------

def test_the_old_transcript_is_copied_aside_first(library):
    ours = episode(library, "Show - S01E01", srt(40))
    queue(library)
    ready, said = begin(ours)
    assert ready and said == []
    copy = kept(library, "tv", "Show", "Season 01", "Show - S01E01.en.srt")
    assert copy.read_text(encoding="utf-8") == srt(40)
    assert int(copy.stat().st_mtime) == OLD
    assert ours.read_text(encoding="utf-8") == srt(40)            # still in the library
    item = item_of(ours)
    assert item["state"] == tr.WAITING and item["kept"] == str(copy) and item["stamp"] == hf.signature(ours)
    line = kept(library, "kept.log").read_text(encoding="utf-8").rstrip("\n").split("\t")
    assert line[1:] == [str(ours), str(copy)]


def test_a_second_try_uses_the_copy_it_has(library):
    ours = episode(library, "Show - S01E01", srt(40))
    queue(library)
    assert begin(ours)[0] and not settle(ours)[0]
    assert begin(ours)[0]
    assert [path.name for path in kept(library, "tv", "Show", "Season 01").iterdir()] == ["Show - S01E01.en.srt"]


@pytest.mark.parametrize("change, why", [
    ("video gone", "its video is no longer there"),
    ("transcript gone", "its transcript is no longer beside the video"),
    ("people's subtitle", "a subtitle that is not PlexMind's own has taken the transcript's place"),
    ("written again", "its transcript was written again since it was queued"),
])
def test_what_changed_since_it_was_queued_is_left_alone(library, change, why):
    ours = episode(library, "Show - S01E01", srt(40))
    queue(library)
    if change == "video gone":
        os.remove(video_of(ours))
    elif change == "transcript gone":
        ours.unlink()
    elif change == "people's subtitle":
        ours.write_text(srt(40, text="- A line people wrote"), encoding="utf-8")
        os.utime(ours, (OLD - 50, OLD - 50))
    else:
        ours.write_text(srt(45), encoding="utf-8")
    ready, said = begin(ours)
    assert not ready and said == [why]
    assert item_of(ours)["state"] == tr.LEFT and item_of(ours)["note"] == why
    assert not kept(library).exists()
    assert tr.lined_up(tr.load_state()) == []


def test_a_video_that_is_not_queued_is_not_begun(library):
    ours = episode(library, "Show - S01E01", srt(40))
    ready, said = begin(ours)
    assert not ready and said == ["it is not on the queue"]


# --- after the video was transcribed -----------------------------------------------

def test_a_new_transcript_in_its_place_is_made_again(library):
    ours = episode(library, "Show - S01E01", srt(40))
    queue(library)
    begin(ours)
    made_again(ours, srt(42, text="A line the new model heard"))
    made, said = settle(ours)
    copy = kept(library, "tv", "Show", "Season 01", "Show - S01E01.en.srt")
    assert made and said == [f"made again; the old transcript is kept as {copy}"]
    assert copy.read_text(encoding="utf-8") == srt(40)
    assert item_of(ours)["state"] == tr.DONE
    # It is not queued again: it was written today.
    assert queue(library)[0] == 0


def test_no_new_transcript_is_tried_once_more_then_left(library):
    ours = episode(library, "Show - S01E01", srt(40))
    queue(library)
    begin(ours)
    made, said = settle(ours)
    assert not made and said == ["no new transcript came out; the old one stays; it is tried once more on a later run"]
    assert item_of(ours)["state"] == tr.WAITING and item_of(ours)["tries"] == 1
    begin(ours)
    made, said = settle(ours)
    assert not made and said == ["no new transcript came out; the old one stays; left as it is after 2 tries"]
    assert item_of(ours)["state"] == tr.LEFT
    assert ours.read_text(encoding="utf-8") == srt(40)
    assert tr.lined_up(tr.load_state()) == []


def test_settling_what_was_not_begun_changes_nothing(library):
    ours = episode(library, "Show - S01E01", srt(40))
    queue(library)
    made, said = settle(ours)
    assert not made and said == ["it was not being made again"]
    assert item_of(ours)["tries"] == 0


def test_a_new_transcript_with_far_less_text_is_not_taken(library):
    ours = episode(library, "Show - S01E01", srt(300))
    queue(library)
    begin(ours)
    made_again(ours, srt(5, text="Mm"))
    made, said = settle(ours)
    assert not made
    aside = kept(library, "not-taken", "tv", "Show", "Season 01", "Show - S01E01.en.srt")
    assert "less than half the old one's text" in said[0] and str(aside) in said[0]
    assert ours.read_text(encoding="utf-8") == srt(300)               # the old one is back
    assert aside.read_text(encoding="utf-8") == srt(5, text="Mm")     # the new one is not thrown away
    assert item_of(ours)["state"] == tr.LEFT


def test_lines_that_only_repeat_do_not_count_as_text(library):
    looping = srt(20) + "\n" + "\n".join(
        block(100 + index, 200 + index * 3, 201 + index * 3, "Thank you for watching, see you next time.") for index in range(200))
    ours = episode(library, "Show - S01E01", looping)
    queue(library)
    begin(ours)
    made_again(ours, srt(20, text="A line the new model heard"))
    assert settle(ours)[0]


def test_audio_in_another_language_takes_a_mislabelled_transcript_away(library):
    chinese = srt(40, text="\u4e00\u53e5\u5c0f\u8bf4\u91cc\u7684\u53f0\u8bcd")
    ours = episode(library, "Film", chinese, folder="movies/Film")
    queue(library)
    begin(ours)
    ours.with_name("Film.zh.srt").write_text(chinese, encoding="utf-8")       # the run found Chinese audio
    made, said = settle(ours)
    assert made and "its audio is not en: the new transcript is Film.zh.srt" in said[0]
    assert not ours.exists()
    assert kept(library, "movies", "Film", "Film.en.srt").read_text(encoding="utf-8") == chinese


def test_audio_in_another_language_leaves_a_transcript_in_latin_letters_beside_it(library):
    # English words with another language's accents: the old model's rendering of the speech, perhaps.
    accented = srt(40, text="Ma\u00f1ana ser\u00e1 otro d\u00eda, coraz\u00f3n m\u00edo")
    ours = episode(library, "Film", accented, folder="movies/Film")
    queue(library)
    assert item_of(ours)["marks"] == ["not in the letters of its language"]
    begin(ours)
    ours.with_name("Film.es.srt").write_text(srt(44, text="Una l\u00ednea nueva"), encoding="utf-8")
    made, said = settle(ours)
    assert made and "The old en one stays beside it" in said[0]
    assert ours.read_text(encoding="utf-8") == accented


def test_a_shorter_transcript_is_taken_when_the_old_one_was_in_another_language(library):
    accented = srt(300, text="Ma\u00f1ana ser\u00e1 otro d\u00eda, coraz\u00f3n m\u00edo")
    ours = episode(library, "Show - S01E01", accented)
    queue(library)
    begin(ours)
    made_again(ours, srt(60, text="A line the new model heard"))
    made, said = settle(ours)
    assert made and said[0].startswith("made again")


def test_audio_in_another_language_leaves_an_english_transcript_beside_it(library):
    ours = episode(library, "Film", srt(40), folder="movies/Film")
    queue(library)
    begin(ours)
    ours.with_name("Film.ja.srt").write_text(srt(40, text="\u53f0\u8a5e"), encoding="utf-8")
    made, said = settle(ours)
    assert made and "The old en one stays beside it" in said[0]
    assert ours.read_text(encoding="utf-8") == srt(40)
    # It gives way to the translation of the new transcript (foreign_transcript.py).
    assert "until the translation job has made a en subtitle from the new transcript" in said[0]
    assert tr.foreign_transcript.replaces(str(ours))


def test_the_english_subtitle_of_a_video_transcribed_in_its_own_language_is_not_queued(library):
    english = episode(library, "Film", srt(40), folder="movies/Film")
    japanese = english.with_name("Film.ja.srt")
    japanese.write_text(srt(40, text="\u53f0\u8a5e"), encoding="utf-8")
    other = episode(library, "Show - S01E01", srt(40))
    assert tr.foreign_transcript.note(str(japanese)) == ""
    count, said = queue(library)
    assert count == 1 and list(tr.load_state()["items"]) == [video_of(other)]
    assert "1 of a video whose speech is transcribed in its own language" in said[-2]


def test_an_english_transcript_does_not_give_way_when_nothing_would_take_its_place(library, monkeypatch):
    monkeypatch.setenv("FOREIGN_INTO", "off")
    ours = episode(library, "Film", srt(40), folder="movies/Film")
    queue(library)
    begin(ours)
    ours.with_name("Film.ja.srt").write_text(srt(40, text="\u53f0\u8a5e"), encoding="utf-8")
    made, said = settle(ours)
    assert made and "The old en one stays beside it" in said[0] and "until the translation job" not in said[0]
    assert not tr.foreign_transcript.replaces(str(ours))


def test_an_english_transcript_the_run_took_away_is_put_back(library):
    ours = episode(library, "Film", srt(40), folder="movies/Film")
    queue(library)
    begin(ours)
    ours.unlink()                                                  # a bilingual title: renamed, and no English came out
    ours.with_name("Film.ko.srt").write_text(srt(40, text="\ub300\uc0ac"), encoding="utf-8")
    made, said = settle(ours)
    assert made and "the old one is back in its place" in said[0]
    assert ours.read_text(encoding="utf-8") == srt(40)


def test_a_subtitle_that_was_there_before_is_not_taken_for_a_new_one(library):
    ours = episode(library, "Film", srt(40), folder="movies/Film")
    other = ours.with_name("Film.zh.srt")
    other.write_text(srt(40, text="\u53f0\u8bcd"), encoding="utf-8")
    os.utime(other, (OLD, OLD))
    queue(library)
    begin(ours)
    made, said = settle(ours)
    assert not made and said[0].startswith("no new transcript came out")


# --- the video's other subtitles ---------------------------------------------------
# A video whose audio turns out to be in another language gets its new
# transcript under that language's name, where a subtitle may sit already.

PEOPLE = "\n".join(block(index + 1, 10 + index * 3, 12 + index * 3, f"- <i>\u53f0\u8a5e {index}</i>") for index in range(40))
HEARD = srt(44, text="\u65b0\u3057\u3044\u53f0\u8a5e")


def test_a_subtitle_the_run_did_not_touch_is_held_only_for_the_try(library):
    ours = episode(library, "Film", srt(40), folder="movies/Film")
    other = ours.with_name("Film.zh.srt")
    other.write_text(srt(40, text="\u53f0\u8bcd"), encoding="utf-8")
    os.utime(other, (OLD, OLD))
    ours.with_name("Film.ai-ja.srt").write_text(srt(3), encoding="utf-8")     # a transcript still being written is not one
    queue(library)
    begin(ours)
    assert sorted(path.name for path in kept(library, "in-progress", "movies", "Film").iterdir()) == ["Film.zh.srt"]
    made_again(ours, srt(42, text="A line the new model heard"))
    assert settle(ours)[0]
    assert not kept(library, "in-progress").exists()
    assert not kept(library, "movies", "Film", "Film.zh.srt").exists()
    assert "replaced" not in item_of(ours) and "beside" not in item_of(ours)
    assert other.read_text(encoding="utf-8") == srt(40, text="\u53f0\u8bcd")


def test_plexminds_own_subtitle_where_the_new_transcript_lands_is_replaced_and_kept(library):
    chinese = srt(40, text="\u4e00\u53e5\u5c0f\u8bf4\u91cc\u7684\u53f0\u8bcd")
    ours = episode(library, "Film", chinese, folder="movies/Film")            # filed as English, in Chinese
    other = ours.with_name("Film.zh.srt")                                    # the translation made from it
    was = srt(40, text="\u4e00\u53e5\u53f0\u8bcd")
    other.write_text(was, encoding="utf-8")
    os.utime(other, (OLD + 100, OLD + 100))
    queue(library)
    begin(ours)
    other.write_text(HEARD, encoding="utf-8")                                # the run found Chinese audio
    made, said = settle(ours)
    assert made and "its audio is not en: the new transcript is Film.zh.srt" in said[0]
    assert "the Film.zh.srt that was there before, PlexMind's own, is kept in" in said[0]
    assert kept(library, "movies", "Film", "Film.zh.srt").read_text(encoding="utf-8") == was
    assert other.read_text(encoding="utf-8") == HEARD
    assert not ours.exists() and not kept(library, "in-progress").exists()
    # Putting the old ones back brings both, and keeps what the run made.
    assert tr.restore([], out=lambda line: None) == 0
    assert ours.read_text(encoding="utf-8") == chinese and other.read_text(encoding="utf-8") == was
    assert kept(library, "made-again", "movies", "Film", "Film.zh.srt").read_text(encoding="utf-8") == HEARD


def test_a_subtitle_people_made_where_the_new_transcript_lands_goes_back(library):
    ours = episode(library, "Film", srt(40), folder="movies/Film")
    theirs = ours.with_name("Film.ja.srt")
    theirs.write_text(PEOPLE, encoding="utf-8")
    os.utime(theirs, (OLD, OLD))
    queue(library)
    begin(ours)
    theirs.write_text(HEARD, encoding="utf-8")                               # the run found Japanese audio
    made, said = settle(ours)
    assert not made and "Film.ja.srt beside it is not PlexMind's own" in said[0]
    assert theirs.read_text(encoding="utf-8") == PEOPLE and int(theirs.stat().st_mtime) == OLD
    assert kept(library, "not-taken", "movies", "Film", "Film.ja.srt").read_text(encoding="utf-8") == HEARD
    assert ours.read_text(encoding="utf-8") == srt(40)
    assert item_of(ours)["state"] == tr.LEFT                                 # not tried again: it would end the same
    assert not kept(library, "in-progress").exists()


def test_a_new_english_transcript_counts_though_another_subtitle_went_back(library):
    ours = episode(library, "Film", srt(40), folder="movies/Film")
    theirs = ours.with_name("Film.ko.srt")
    theirs.write_text(PEOPLE, encoding="utf-8")
    os.utime(theirs, (OLD, OLD))
    queue(library)
    begin(ours)
    theirs.write_text(HEARD, encoding="utf-8")                               # a bilingual title: both come out
    made_again(ours, srt(42, text="A line the new model heard"))
    made, said = settle(ours)
    assert made and "Film.ko.srt, which is not PlexMind's own, is back in its place" in said[0]
    assert theirs.read_text(encoding="utf-8") == PEOPLE


def test_what_a_stopped_try_held_is_settled_before_the_next_try(library):
    ours = episode(library, "Film", srt(40), folder="movies/Film")
    theirs = ours.with_name("Film.ja.srt")
    theirs.write_text(PEOPLE, encoding="utf-8")
    os.utime(theirs, (OLD, OLD))
    queue(library)
    begin(ours)
    theirs.write_text(HEARD, encoding="utf-8")                               # written over, and then the run was stopped
    ready, _said = begin(ours)
    assert ready
    assert theirs.read_text(encoding="utf-8") == PEOPLE
    assert kept(library, "in-progress", "movies", "Film", "Film.ja.srt").read_text(encoding="utf-8") == PEOPLE
    assert kept(library, "not-taken", "movies", "Film", "Film.ja.srt").read_text(encoding="utf-8") == HEARD


def test_a_run_stopped_after_the_new_transcript_was_written_counts(library):
    ours = episode(library, "Show - S01E01", srt(40))
    queue(library)
    begin(ours)
    made_again(ours, srt(42, text="A line the new model heard"))
    # The run was stopped before it looked at the result. The next one does.
    ready, said = begin(ours)
    assert not ready and said[0].startswith("made again by a run that was stopped")
    assert item_of(ours)["state"] == tr.DONE


# --- translations made from the old transcript --------------------------------------

def translation(transcript, lang="zh", cues=40):
    path = transcript.with_name(transcript.name[:-len(".en.srt")] + f".{lang}.srt")
    path.write_text(srt(cues, text="\u4e00\u53e5\u53f0\u8bcd"), encoding="utf-8")
    os.utime(path, (OLD + 100, OLD + 100))
    return path


def last_record(path):
    lines = [json.loads(line) for line in redo.record_path().read_text(encoding="utf-8").splitlines()]
    return [entry for entry in lines if entry["file"] == str(path)][-1]


def test_the_local_models_translations_are_noted_for_the_redo(library):
    ours = episode(library, "Show - S01E01", srt(40))
    chinese = translation(ours)
    queue(library)
    begin(ours)
    made_again(ours, srt(42, text="A line the new model heard"))
    made, said = settle(ours)
    assert made and said[0].endswith("; 1 translation(s) made from the old one noted for the redo")
    entry = last_record(chinese)
    assert (entry["by"], entry["note"]) == ("local", "its source was transcribed again")
    # The new transcript has other lines; the note still has the redo make the translation again.
    assert redo.why_not(str(ours), str(chinese)) == ""


def test_a_translation_is_not_noted_when_the_transcript_was_not_made_again(library):
    ours = episode(library, "Show - S01E01", srt(40))
    translation(ours)
    queue(library)
    begin(ours)
    assert not settle(ours)[0]
    assert not redo.record_path().exists()


def test_the_agents_translations_are_noted_only_when_asked(library, monkeypatch):
    first = episode(library, "Show - S01E01", srt(40))
    second = episode(library, "Show - S01E02", srt(40))
    by_agent_kept, by_agent_again = translation(first), translation(second)
    redo.record(str(by_agent_kept), "agent")
    redo.record(str(by_agent_again), "agent")
    queue(library)
    begin(first)
    made_again(first, srt(42, text="A line the new model heard"))
    assert settle(first) == (True, [f"made again; the old transcript is kept as {item_of(first)['kept']}"])
    assert last_record(by_agent_kept)["by"] == "agent"

    monkeypatch.setenv("TRANSCRIPT_REDO_TRANSLATIONS", "all")
    begin(second)
    made_again(second, srt(42, text="A line the new model heard"))
    assert settle(second)[1][0].endswith("; 1 translation(s) made from the old one noted for the redo")
    assert last_record(by_agent_again)["by"] == "local"


def test_a_translation_people_made_is_never_noted(library, monkeypatch):
    monkeypatch.setenv("TRANSCRIPT_REDO_TRANSLATIONS", "all")
    ours = episode(library, "Show - S01E01", srt(40))
    theirs = ours.with_name("Show - S01E01.zh.srt")
    theirs.write_text(srt(33, watermark=False, text="\u4eba\u5199\u7684\u53f0\u8bcd", step=4), encoding="utf-8")
    queue(library)
    begin(ours)
    made_again(ours, srt(42, text="A line the new model heard"))
    assert settle(ours)[0]
    assert not redo.record_path().exists() or last_record(theirs)["by"] != "local"


# --- for translation, and by hand ---------------------------------------------------

def test_what_waits_on_the_queue_is_known_by_transcript_and_by_video(library):
    ours = episode(library, "Show - S01E01", srt(40))
    other = episode(library, "Show - S01E02", srt(40), written=None)
    assert not tr.is_waiting(str(ours))
    queue(library)
    assert tr.is_waiting(str(ours)) and tr.is_waiting(video_of(ours))
    assert not tr.is_waiting(str(other))
    begin(ours)
    made_again(ours, srt(42, text="A line the new model heard"))
    settle(ours)
    assert not tr.is_waiting(str(ours))


def test_the_waiting_transcripts_are_listed_for_the_translation_job(library, capfdbinary):
    first = episode(library, "Show - S01E01", srt(40), written=OLD)
    second = episode(library, "Show - S01E02", srt(40), written=OLD + 10)
    assert tr.main(["transcript_redo.py", "waiting"]) == 0
    assert capfdbinary.readouterr().out == b""
    queue(library)
    begin(first)
    made_again(first, srt(42, text="A line the new model heard"))
    settle(first)
    assert tr.main(["transcript_redo.py", "waiting"]) == 0
    assert capfdbinary.readouterr().out == os.fsencode(str(second)) + b"\0"


def test_stop_takes_the_waiting_ones_off_and_keeps_what_was_done(library):
    done = episode(library, "Show - S01E01", srt(40), written=OLD)
    waiting = episode(library, "Show - S01E02", srt(40), written=OLD + 10)
    queue(library)
    begin(done)
    made_again(done, srt(42, text="A line the new model heard"))
    settle(done)
    said = []
    assert tr.stop(out=said.append) == 1
    assert said[0].startswith("TRANSCRIPT REDO: 1 transcript(s) taken off the queue")
    assert list(tr.load_state()["items"]) == [video_of(done)]
    assert waiting.read_text(encoding="utf-8") == srt(40)


def test_status_counts_and_says_why_some_were_left(library):
    done = episode(library, "Show - S01E01", srt(40), written=OLD)
    left = episode(library, "Show - S01E02", srt(40), written=OLD + 10)
    episode(library, "Show - S01E03", srt(40), written=OLD + 20)
    queue(library)
    begin(done)
    made_again(done, srt(42, text="A line the new model heard"))
    settle(done)
    left.unlink()
    begin(left)
    said = []
    tr.status(out=said.append)
    assert said[0] == ("TRANSCRIPT REDO: 1 wait to be made again, 1 were made again, 1 were left as they are, "
                       "0 were put back by hand.")
    assert said[1] == f"TRANSCRIPT REDO: left as it is: {left} (its transcript is no longer beside the video)"


def test_restore_puts_the_old_transcript_back_and_keeps_the_new_one(library):
    ours = episode(library, "Show - S01E01", srt(40))
    queue(library)
    begin(ours)
    new = srt(42, text="A line the new model heard")
    made_again(ours, new)
    settle(ours)
    said = []
    assert tr.restore([], out=said.append) == 0
    assert said[0] == f"TRANSCRIPT REDO: put back {ours}"
    assert ours.read_text(encoding="utf-8") == srt(40) and int(ours.stat().st_mtime) == OLD
    assert kept(library, "made-again", "tv", "Show", "Season 01", "Show - S01E01.en.srt").read_text(encoding="utf-8") == new
    assert item_of(ours)["state"] == tr.BACK
    # Put back by hand: it is old again by its date, and still not queued.
    count, summary = queue(library)
    assert count == 0 and "1 put back by hand" in summary[0]


def test_restore_by_name_refuses_what_was_not_made_again(library):
    ours = episode(library, "Show - S01E01", srt(40))
    queue(library)
    said = []
    assert tr.restore([str(ours)], out=said.append) == 1
    assert said[0] == f"TRANSCRIPT REDO: {ours} is not among the transcripts made again."
    assert ours.read_text(encoding="utf-8") == srt(40)


# --- the command line ----------------------------------------------------------------

def test_a_day_that_is_no_day_is_refused(library, capsys):
    episode(library, "Show - S01E01", srt(40))
    assert tr.main(["transcript_redo.py", "queue", "soon", str(library / "tv")]) == 2
    assert "is not a day" in capsys.readouterr().out
    assert not tr.state_path().exists()


def test_the_queue_command_prints_the_total(library, capsys):
    episode(library, "Show - S01E01", srt(40))
    assert tr.main(["transcript_redo.py", "queue", "2026-01-01", str(library / "tv"), str(library / "not there")]) == 0
    assert capsys.readouterr().out.rstrip("\n").endswith("TOTAL:1")
    transcript = library / "tv" / "Show" / "Season 01" / "Show - S01E01.en.srt"
    assert tr.main(["transcript_redo.py", "waiting", str(transcript)]) == 0
    assert tr.main(["transcript_redo.py", "waiting", str(transcript.with_name("Other.en.srt"))]) == 1
