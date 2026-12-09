"""subtitle_tidy.py: display time, made-up lines and line breaks of
PlexMind's subtitles. Examples are real lines from the library audit."""
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import subtitle_tidy as tidy  # noqa: E402

WATERMARK = {"start": 0.0, "end": 5.0, "lines": ["{\\an8}<i>Brought to you by PlexMind</i>"]}


def cue(start, end, *lines):
    return {"start": start, "end": end, "lines": list(lines)}


# --- display time ----------------------------------------------------------------

def test_short_line_stretched_over_silence_is_cut_to_reading_time():
    new, changes = tidy.tidy_english([cue(10, 24, "Oh!")])
    assert new[0]["end"] == 15.0            # 5 s, not 14
    assert changes == {10.0: 15.0}


def test_normal_and_long_lines_keep_their_time():
    slow = "I wanted to push these ladies outside of their comfort zone."   # 50 letters -> 10.3 s allowed
    new, changes = tidy.tidy_english([cue(1, 3, "Yeah."), cue(5, 14, slow)])
    assert [c["end"] for c in new] == [3, 14]
    assert changes == {}


def test_filler_over_music_is_dropped_but_a_real_thank_you_stays():
    new, changes = tidy.tidy_english([cue(0, 29.98, "Thank you."), cue(40, 41.2, "Thank you."),
                                      cue(50, 62, "Thanks for watching!"), cue(70, 71, "Hello."),
                                      cue(80, 89, "You!")])
    assert [c["start"] for c in new] == [40, 70, 80]
    assert new[2]["end"] == 85.0             # a shouted "You!" stays, just shorter
    assert changes == {0.0: None, 50.0: None, 80.0: 85.0}


def test_captioning_credits_are_dropped_however_short():
    credits = ["Subtitles by the Amara.org community", "Transcription by CastingWords", "Captions by Rev.com"]
    new, changes = tidy.tidy_english([cue(i * 3, i * 3 + 1.5, t) for i, t in enumerate(credits)])
    assert new == [] and len(changes) == 3


def test_translated_by_can_be_dialogue_so_stays_when_short():
    new, _ = tidy.tidy_english([cue(0, 2, "Translated by my cousin.")])
    assert new[0]["lines"] == ["Translated by my cousin."]


def test_greek_and_broken_characters_in_an_english_line_are_dropped():
    lines = ["of ό, très, gli ans untuk melanch corporations .", "�cek locations even though this is so crap.",
             "�� carries a FEMALE"]
    new, changes = tidy.tidy_english([cue(i, i + 1, t) for i, t in enumerate(lines)] + [cue(9, 10, "Fine.")])
    assert [c["lines"] for c in new] == [["Fine."]] and len(changes) == 3


def test_garbled_mixed_script_lines_are_dropped():
    lines = ["As you doesn't find any suspicion, if your同 forts Paper would be found,",
             "Ties of天下 and Ferris", "是啊!", "Mental handicap мы ротspe説"]
    new, changes = tidy.tidy_english([cue(i, i + 1, t) for i, t in enumerate(lines)] + [cue(9, 10, "Fine.")])
    assert [plain["lines"] for plain in new] == [["Fine."]]
    assert len(changes) == 4


def test_foreign_script_kept_for_a_transcript_in_another_language():
    new, changes = tidy.tidy_english([cue(0, 2, "你好嗎？")], drop_foreign_script=False)
    assert new[0]["lines"] == ["你好嗎？"] and changes == {}


def test_lenient_mode_keeps_a_downloaded_signs_real_text():
    new, _ = tidy.tidy_english([cue(0, 2, "東京 (Tokyo)"), cue(3, 4, "Who is Square笑"),
                                cue(5, 6, "They use being the一点,")], strict=False)
    assert [c["lines"][0] for c in new] == ["東京 (Tokyo)"]


def test_watermark_and_styled_lines_untouched():
    sign = cue(10, 40, "{\\an8}EXIT")
    new, changes = tidy.tidy_english([WATERMARK, sign])
    assert new == [WATERMARK, sign] and changes == {}


def test_translation_gets_the_same_timing_changes():
    english, changes = tidy.tidy_english([cue(0, 29.98, "Thank you."), cue(30, 44, "Oh!"), cue(50, 52, "Yes.")])
    zh = [WATERMARK, cue(0, 29.98, "謝謝。"), cue(30.001, 44, "哦！"), cue(50, 52, "是。")]
    new, changed = tidy.apply_changes(zh, changes)
    assert changed == 2
    assert [(c["start"], c["end"]) for c in new] == [(0.0, 5.0), (30.001, 35.0), (50, 52)]


# --- line breaks -------------------------------------------------------------------

def test_long_chinese_line_breaks_at_a_comma_and_drops_it():
    lines = tidy.wrap_lines(["我想把這些女士推離舒適圈，強迫她們與原本不會接觸的人互動。"], "zh")
    assert lines == ["我想把這些女士推離舒適圈", "強迫她們與原本不會接觸的人互動。"]


def test_chinese_never_breaks_inside_a_latin_word():
    lines = tidy.wrap_lines(["你不會去Booking.com訂一個禮拜後的行程然後說好"], "zh")
    assert len(lines) == 2 and "Booking.com" in "".join(lines) and all("Booking.com" in l or "Booking" not in l for l in lines)


def test_three_or_four_short_rows_become_two():
    zh = tidy.wrap_lines(["每次選舉之夜，總讓人覺得，", "民調其實", "有點不准。"], "zh")
    assert len(zh) == 2 and "".join(zh) == "每次選舉之夜，總讓人覺得民調其實有點不准。"
    es = tidy.wrap_lines(["Tenemos que ser realmente honestos en la", "profesión de las encuestas: se cometieron",
                          "algunos errores reales en esta elección y", "grandes fallos."], "es-MX")
    assert len(es) == 2


def test_short_chinese_line_unchanged():
    assert tidy.wrap_lines(["你喜歡這回音嗎？"], "zh") == ["你喜歡這回音嗎？"]


def test_long_spanish_line_breaks_near_the_middle_after_punctuation():
    text = "Quería sacar a estas mujeres de su zona de confort, y obligarlas a convivir con gente nueva."
    lines = tidy.wrap_lines([text], "es-MX")
    assert lines == ["Quería sacar a estas mujeres de su zona de confort,", "y obligarlas a convivir con gente nueva."]


def test_line_never_ends_on_an_article():
    lines = tidy.wrap_lines(["I feel like I should be grabbing money at the end of the Crystal Maze."], "en")
    assert not lines[0].split()[-1].lower() in {"the", "a", "of", "to"}
    assert " ".join(lines) == "I feel like I should be grabbing money at the end of the Crystal Maze."


def test_dialogue_and_tags_keep_their_breaks_italic_is_carried():
    dialogue = ["- Is it warm in there, really warm, like properly warm?", "- It's warm and loud."]
    assert tidy.wrap_lines(dialogue, "en") == dialogue
    italic = tidy.wrap_lines(["<i>The world is changed. I feel it in the water. I feel it in the earth.</i>"], "en")
    assert len(italic) == 2 and all(l.startswith("<i>") and l.endswith("</i>") for l in italic)


def test_wrap_keeps_timing_and_cue_count():
    cues = [WATERMARK, cue(1, 4, "我想把這些女士推離舒適圈，強迫她們與原本不會接觸的人互動。"), cue(5, 6, "好。")]
    new, changed = tidy.wrap(cues, "zh")
    assert changed == 1 and len(new) == 3
    assert [(c["start"], c["end"]) for c in new] == [(c["start"], c["end"]) for c in cues]


# --- files -------------------------------------------------------------------------

ENGLISH = """0
00:00:00,000 --> 00:00:05,000
{\\an8}<i>Brought to you by PlexMind</i>

1
00:00:05,000 --> 00:00:29,980
Thank you.

2
00:00:30,000 --> 00:00:44,000
Oh!

3
00:00:45,000 --> 00:00:48,000
In other words, you break us up because you're not coupled up, right?
"""

CHINESE = """0
00:00:00,000 --> 00:00:05,000
{\\an8}<i>Brought to you by PlexMind</i>

1
00:00:05,000 --> 00:00:29,980
謝謝。

2
00:00:30,000 --> 00:00:44,000
哦！

3
00:00:45,000 --> 00:00:48,000
換句話說，你拆散我們，只因你無法成雙，對吧？
"""


def _library(tmp_path, *args):
    env = {"MOVIE_DIR": str(tmp_path / "movies"), "TV_DIR": str(tmp_path / "tv"), "WATERMARK_SEARCH": "PlexMind",
           "DATA_DIR": str(tmp_path / "data")}
    with patch.dict(os.environ, env):
        return tidy.library(*args)


def _setup(tmp_path):
    show = tmp_path / "tv" / "Show"
    show.mkdir(parents=True)
    (tmp_path / "movies").mkdir()
    (show / "Show - S01E01.en.srt").write_text(ENGLISH, encoding="utf-8")
    (show / "Show - S01E01.zh.srt").write_text(CHINESE, encoding="utf-8")
    downloaded = "1\n00:00:01,000 --> 00:00:20,000\nOh!\n"
    (show / "Show - S01E01.es.srt").write_text(downloaded, encoding="utf-8")
    return show, downloaded


def test_library_dry_run_writes_nothing(tmp_path, capsys):
    show, _ = _setup(tmp_path)
    _library(tmp_path, False)
    out = capsys.readouterr().out
    assert "english lines dropped: 1" in out and "english lines shortened: 1" in out and "dry run" in out
    assert (show / "Show - S01E01.en.srt").read_text(encoding="utf-8") == ENGLISH


def test_library_apply_changes_english_and_its_translation_not_others(tmp_path, capsys):
    show, downloaded = _setup(tmp_path)
    _library(tmp_path, True)
    en = tidy.parse((show / "Show - S01E01.en.srt").read_text(encoding="utf-8"))
    zh = tidy.parse((show / "Show - S01E01.zh.srt").read_text(encoding="utf-8"))
    assert [(c["start"], c["end"]) for c in en] == [(c["start"], c["end"]) for c in zh] == [(0, 5), (30, 35), (45, 48)]
    assert len(en[2]["lines"]) == 2 and len(zh[2]["lines"]) == 2
    assert "PlexMind" in en[0]["lines"][0]
    assert (show / "Show - S01E01.es.srt").read_text(encoding="utf-8") == downloaded
    backups = sorted(p.name for p in (tmp_path / "data" / "quarantine").rglob("*.srt"))
    assert backups == ["Show - S01E01.en.srt", "Show - S01E01.zh.srt"]
    original = next((tmp_path / "data" / "quarantine").rglob("Show - S01E01.en.srt"))
    assert original.read_text(encoding="utf-8") == ENGLISH


def test_library_skips_a_video_whose_translation_is_being_written(tmp_path, capsys):
    show, _ = _setup(tmp_path)
    (show / "Show - S01E01.es-MX.temp").write_text("", encoding="utf-8")
    _library(tmp_path, True)
    assert "skipped (translation in progress): 1" in capsys.readouterr().out
    assert (show / "Show - S01E01.en.srt").read_text(encoding="utf-8") == ENGLISH


def test_cli_wrap_and_english(tmp_path, capsys):
    path = tmp_path / "x.zh.srt"
    path.write_text(CHINESE, encoding="utf-8")
    assert tidy.main(["subtitle_tidy.py", "wrap", str(path), "zh"]) == 0
    assert capsys.readouterr().out.strip() == "1"
    en = tmp_path / "x.en.srt"
    en.write_text(ENGLISH, encoding="utf-8")
    assert tidy.main(["subtitle_tidy.py", "english", str(en)]) == 0
    assert capsys.readouterr().out.strip() == "2"
    assert len(tidy.parse(en.read_text(encoding="utf-8"))) == 3


RUN_ON = """10
00:00:42,000 --> 00:00:43,000
-veronica green
11
00:00:43,000 --> 00:00:46,000
你的開心露營look。
12
00:00:46,000 --> 00:00:49,000
今夜的這套look。

13
00:00:51,000 --> 00:00:53,000
這太耀眼了。
"""


def test_run_together_cues_are_split_apart():
    cues = tidy.parse(RUN_ON)
    assert [c["lines"] for c in cues] == [["-veronica green"], ["你的開心露營look。"], ["今夜的這套look。"], ["這太耀眼了。"]]
    assert tidy.run_on(RUN_ON) and not tidy.run_on(tidy.render(cues))


def test_a_number_alone_in_dialogue_is_not_a_cue_break():
    text = "1\n00:00:01,000 --> 00:00:03,000\nPick a number.\n35\n\n2\n00:00:04,000 --> 00:00:05,000\nOK.\n"
    assert [c["lines"] for c in tidy.parse(text)] == [["Pick a number.", "35"], ["OK."]]


def test_second_pass_changes_nothing():
    cues = [cue(10, 24, "Oh!"), cue(30, 60, "Thank you."), cue(61, 63, "Fine.")]
    once, _ = tidy.tidy_english(cues)
    again, changes = tidy.tidy_english(tidy.parse(tidy.render(once)))
    assert changes == {}


def test_library_repairs_run_together_translation(tmp_path, capsys):
    show, _ = _setup(tmp_path)
    broken = CHINESE.replace("謝謝。\n\n2", "謝謝。\n2")
    (show / "Show - S01E01.zh.srt").write_text(broken, encoding="utf-8")
    _library(tmp_path, True)
    out = capsys.readouterr().out
    assert "files with run-together cues repaired: 1" in out
    assert not tidy.run_on((show / "Show - S01E01.zh.srt").read_text(encoding="utf-8"))


def test_wrapping_twice_changes_nothing():
    lines = ["我想把這些女士推離舒適圈，強迫她們與原本不會接觸的人互動，然後看看會發生什麼事情。"]
    once = tidy.wrap_lines(lines, "zh")
    assert tidy.wrap_lines(once, "zh") == once
    es = tidy.wrap_lines(["Quería sacar a estas mujeres de su zona de confort, y obligarlas a convivir con gente nueva y distinta."], "es-MX")
    assert tidy.wrap_lines(es, "es-MX") == es


def test_library_fixes_translation_of_a_downloaded_english(tmp_path, capsys):
    show, _ = _setup(tmp_path)
    english = show / "Show - S01E01.en.srt"
    english.write_text(ENGLISH.replace("Brought to you by PlexMind", "Downloaded"), encoding="utf-8")
    broken = CHINESE.replace("謝謝。\n\n2", "謝謝。\n2")
    (show / "Show - S01E01.zh.srt").write_text(broken, encoding="utf-8")
    _library(tmp_path, True)
    assert "files with run-together cues repaired: 1" in capsys.readouterr().out
    zh = tidy.parse((show / "Show - S01E01.zh.srt").read_text(encoding="utf-8"))
    assert len(zh) == 4 and len(zh[3]["lines"]) == 2 and zh[1]["end"] == 29.98   # wrapped and repaired, timing kept
    assert "Downloaded" in english.read_text(encoding="utf-8")


def test_library_twice_changes_nothing_the_second_time(tmp_path, capsys):
    _setup(tmp_path)
    _library(tmp_path, True)
    capsys.readouterr()
    _library(tmp_path, False)
    assert "files changed: 0" in capsys.readouterr().out


EMBEDDED = """51
00:03:58,120 --> 00:03:59,120
你在做什麼？5600:03:59,120 --> 00:04:00,120嗎啡。5700:04:00,120 --> 00:04:01,120我不想要。
5800:04:01,120 --> 00:04:02,120你得用這個。

56
00:03:59,120 --> 00:04:00,120
嗎啡。
"""


def test_cues_written_inline_are_split_out_once():
    cues = tidy.parse(EMBEDDED)
    assert [(c["start"], c["lines"]) for c in cues] == [
        (238.12, ["你在做什麼？"]), (239.12, ["嗎啡。"]), (240.12, ["我不想要。"]), (241.12, ["你得用這個。"])]
    assert tidy.run_on(EMBEDDED) and not tidy.run_on(tidy.render(cues))


def test_a_time_mentioned_in_dialogue_is_not_a_cue():
    text = "1\n00:00:01,000 --> 00:00:03,000\nMeet me at 10:30, OK?\n"
    assert tidy.parse(text)[0]["lines"] == ["Meet me at 10:30, OK?"]


# --- legacy watermark --------------------------------------------------------------

LEGACY_BEL = "{\x07n8}<i>Brought to you by Fine ChAInesium</i>"
LEGACY = "{\\an8}<i>Brought to you by Fine ChAInesium</i>"
LEGACY_FILE = (
    "1\n00:00:00,000 --> 00:00:05,000\n" + LEGACY_BEL + "\n\n"
    "2\n00:00:06,000 --> 00:00:08,500\nHola.\n\n"
    "3\n00:00:09,000 --> 00:00:11,000\n¿Dónde estás?\n\n"
)


def test_legacy_watermark_is_recognised_in_every_form():
    with patch.dict(os.environ, {"WATERMARK_SEARCH": "PlexMind"}):
        for text in (LEGACY_BEL, LEGACY, "{n8}<i>Brought to you by Fine ChAInesium</i>",
                     "{\\an8<i>Brought to you by Fine ChAInesium</i>}"):
            assert tidy.is_watermark(cue(0, 5, text)), text
        assert not tidy.is_watermark(cue(0, 5, "Brought to you by the letter B."))


def test_legacy_watermark_gets_the_current_text_and_keeps_its_timing():
    cues = [cue(0, 5, LEGACY_BEL), cue(6, 8.5, "Hola."), cue(9, 11, "¿Dónde estás?")]
    with patch.dict(os.environ, {"WATERMARK_SEARCH": "PlexMind"}):
        os.environ.pop("WATERMARK_TEXT", None)
        new, n = tidy.repair_legacy_watermark(cues)
    assert n == 1
    assert new[0] == WATERMARK
    assert new[1:] == cues[1:]


def test_legacy_watermark_uses_configured_watermark_text():
    with patch.dict(os.environ, {"WATERMARK_SEARCH": "Bob", "WATERMARK_TEXT": "Subs by Bob"}):
        new, n = tidy.repair_legacy_watermark([cue(0, 5, LEGACY)])
    assert n == 1 and new == [cue(0, 5, "Subs by Bob")]


def test_legacy_watermark_next_to_a_current_one_is_dropped():
    cues = [cue(0, 5, LEGACY_BEL), WATERMARK, cue(6, 8, "Hi.")]
    with patch.dict(os.environ, {"WATERMARK_SEARCH": "PlexMind"}):
        os.environ.pop("WATERMARK_TEXT", None)
        new, n = tidy.repair_legacy_watermark(cues)
    assert n == 1 and new == [WATERMARK, cue(6, 8, "Hi.")]


def test_current_watermark_alone_is_left_alone():
    cues = [WATERMARK, cue(6, 8, "Hi.")]
    with patch.dict(os.environ, {"WATERMARK_SEARCH": "PlexMind"}):
        os.environ.pop("WATERMARK_TEXT", None)
        assert tidy.repair_legacy_watermark(cues) == (cues, 0)


def test_library_legacy_mark(tmp_path, capsys, monkeypatch):
    # Short names: the quarantine copy repeats the whole path (Windows MAX_PATH).
    movie = tmp_path / "movies" / "F"
    movie.mkdir(parents=True)
    (tmp_path / "tv").mkdir()
    path = movie / "F.es.srt"
    path.write_text(LEGACY_FILE, encoding="utf-8")
    monkeypatch.delenv("WATERMARK_TEXT", raising=False)
    _library(tmp_path, False)
    out = capsys.readouterr().out
    assert "legacy watermarks replaced: 1" in out and "files changed: 1" in out
    assert path.read_text(encoding="utf-8") == LEGACY_FILE           # dry run
    _library(tmp_path, True)
    assert "legacy watermarks replaced: 1" in capsys.readouterr().out
    new = tidy.parse(path.read_text(encoding="utf-8"))
    old = tidy.parse(LEGACY_FILE)
    assert new[0] == WATERMARK
    assert new[1:] == old[1:]
    assert "\x07" not in path.read_text(encoding="utf-8")
    backup = next((tmp_path / "data" / "quarantine").rglob("F.es.srt"))
    assert backup.read_text(encoding="utf-8") == LEGACY_FILE
    _library(tmp_path, False)                                         # settled in one pass
    assert "files changed: 0" in capsys.readouterr().out


def test_library_legacy_pair(tmp_path, capsys, monkeypatch):
    show = tmp_path / "tv" / "Show"
    show.mkdir(parents=True)
    (tmp_path / "movies").mkdir()
    english = "1\n00:00:00,000 --> 00:00:05,000\n" + LEGACY_BEL + "\n\n2\n00:00:06,000 --> 00:00:08,000\nHi.\n\n"
    (show / "Show - S01E01.en.srt").write_text(english, encoding="utf-8")
    (show / "Show - S01E01.es.srt").write_text(LEGACY_FILE, encoding="utf-8")
    monkeypatch.delenv("WATERMARK_TEXT", raising=False)
    _library(tmp_path, True)
    out = capsys.readouterr().out
    assert "english files: 1" in out and "legacy watermarks replaced: 2" in out
    for name in ("Show - S01E01.en.srt", "Show - S01E01.es.srt"):
        assert tidy.parse((show / name).read_text(encoding="utf-8"))[0] == WATERMARK

def test_translated_legacy_watermarks_are_recognised():
    with patch.dict(os.environ, {"WATERMARK_SEARCH": "PlexMind"}):
        for text in ("Traído por Fine ChAInesium", "由 Fine ChAInesium 呈獻",
                     "{\x07n8}<i>Te lo presenta Fine ChAInesium</i>",
                     "{\\an8}<i>由 Fine ChAInesium 呈現</i><i>由 Fine ChAInesium 呈現</i>}"):
            assert tidy.is_watermark(cue(0, 5, text)), text


def test_raw_repair_changes_only_the_watermark_line(monkeypatch):
    monkeypatch.setenv("WATERMARK_SEARCH", "PlexMind")
    monkeypatch.delenv("WATERMARK_TEXT", raising=False)
    crlf = "\ufeff0\r\n00:00:00,000 --> 00:00:05,000\r\nTraído por Fine ChAInesium\r\n\r\n7\r\n00:00:06.000 --> 00:00:08,000\r\nHola.\r\n"
    new, replaced, removed = tidy.replace_legacy_watermark_text(crlf)
    assert (replaced, removed) == (1, 0)
    assert new == crlf.replace("Traído por Fine ChAInesium", "{\\an8}<i>Brought to you by PlexMind</i>")


def test_raw_repair_removes_a_legacy_cue_next_to_a_current_one(monkeypatch):
    monkeypatch.setenv("WATERMARK_SEARCH", "PlexMind")
    text = ("1\n00:00:00,000 --> 00:00:05,000\n{\\an8}<i>Brought to you by PlexMind</i>\n\n"
            "2\n00:00:00,000 --> 00:00:05,000\n" + LEGACY_BEL + "\n\n"
            "3\n00:00:06,000 --> 00:00:08,000\nHi.\n")
    new, replaced, removed = tidy.replace_legacy_watermark_text(text)
    assert (replaced, removed) == (0, 1)
    assert "ChAInesium" not in new and new.endswith("3\n00:00:06,000 --> 00:00:08,000\nHi.\n")
    assert tidy.replace_legacy_watermark_text(new) == (new, 0, 0)


def test_library_watermark_only_touches_nothing_else(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("WATERMARK_TEXT", raising=False)
    movie = tmp_path / "movies" / "F"
    movie.mkdir(parents=True)
    (tmp_path / "tv").mkdir()
    long_line = "1\n00:00:00,000 --> 00:00:05,000\n" + LEGACY_BEL + "\n\n2\n00:00:10,000 --> 00:00:40,000\nOh!\n\n"
    path = movie / "F.en.srt"
    path.write_bytes(long_line.encode("utf-8"))
    env = {"MOVIE_DIR": str(tmp_path / "movies"), "TV_DIR": str(tmp_path / "tv"),
           "WATERMARK_SEARCH": "PlexMind", "DATA_DIR": str(tmp_path / "data")}
    with patch.dict(os.environ, env):
        tidy.main(["x", "library", "--watermark-only"])
        assert "files with a legacy watermark: 1" in capsys.readouterr().out
        assert path.read_bytes() == long_line.encode("utf-8")
        tidy.main(["x", "library", "--apply", "--watermark-only"])
    assert path.read_bytes() == long_line.replace(LEGACY_BEL, WATERMARK["lines"][0]).encode("utf-8")   # "Oh!" keeps its 30 s
    backup = next((tmp_path / "data" / "quarantine").rglob("F.en.srt"))
    assert backup.read_bytes() == long_line.encode("utf-8")