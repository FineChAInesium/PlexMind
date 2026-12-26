"""A subtitle people made comes before PlexMind's own transcript (scripts/human_first.py)."""
import importlib.util
import json
import os
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("human_first", ROOT / "scripts" / "human_first.py")
hf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hf)

WATERMARK = "1\n00:00:00,000 --> 00:00:03,000\n{\\an8}<i>Brought to you by PlexMind</i>\n"


def srt(cues, watermark=False, shift=0, text="A line of the scene"):
    blocks = [WATERMARK] if watermark else []
    for index in range(cues):
        at = 10 + index * 3 + shift
        blocks.append(f"{index + 2}\n00:{at // 60:02d}:{at % 60:02d},000 --> 00:{at // 60:02d}:{at % 60:02d},900\n{text} {index}.\n")
    return "\n".join(blocks)


def track(language="eng", codec="subrip", frames=None, title=None, forced=0, sdh=0, key="NUMBER_OF_FRAMES"):
    tags = {"language": language}
    if title:
        tags["title"] = title
    if frames is not None:
        tags[key] = str(frames)
    return {"codec_name": codec, "tags": tags, "disposition": {"forced": forced, "hearing_impaired": sdh}}


class Tools:
    """Stands in for ffprobe. TRACKS: the subtitle tracks of each video, by
    file name; WINDOWS: the lines a track has in the five minutes asked for,
    by file name and track position."""

    def __init__(self, tracks, windows=None):
        self.tracks, self.windows, self.calls, self.asked = tracks, windows or {}, [], []

    def __call__(self, command, **_kwargs):
        assert command[0] == "ffprobe", command
        name = os.path.basename(command[-1])
        if "-read_intervals" in command:
            self.calls.append(f"window {name}")
            self.asked.append(command[command.index("-read_intervals") + 1])
            position = int(command[command.index("-select_streams") + 1].split(":")[-1])
            lines = self.windows.get(name, {}).get(position)
            if lines is None:
                return SimpleNamespace(stdout="{}", returncode=1)
            return SimpleNamespace(stdout=json.dumps({"streams": [{"nb_read_packets": str(lines)}]}), returncode=0)
        self.calls.append(f"probe {name}")
        if name not in self.tracks:
            return SimpleNamespace(stdout="", returncode=1)
        return SimpleNamespace(stdout=json.dumps({"streams": self.tracks[name]}), returncode=0)

    def count(self, kind):
        return sum(call.startswith(kind) for call in self.calls)


@pytest.fixture
def library(tmp_path, monkeypatch):
    for name in ("HUMAN_FIRST_DIR", "HUMAN_FIRST_LANGUAGE", "HUMAN_FIRST_MIN_SHARE", "TRANSCRIPTION_LANGUAGE",
                 "WATERMARK_SEARCH", "TRANSLATION_REDO_KEEP_DIR", "SIDE_BY_SIDE_JOBS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("VIDEO_CLAIM_DIR", str(tmp_path / "claims"))
    (tmp_path / "tv").mkdir()
    (tmp_path / "movies").mkdir()
    return tmp_path


def episode(library, name, transcript=None, folder="tv/Show/Season 01", suffix=".en.srt"):
    """A video and, with TRANSCRIPT, the subtitle beside it. Returns that subtitle's path."""
    where = library / folder
    where.mkdir(parents=True, exist_ok=True)
    (where / f"{name}.mkv").write_bytes(b"video")
    path = where / f"{name}{suffix}"
    if transcript is not None:
        path.write_text(transcript, encoding="utf-8")
    return path


def run(library, tools, apply=True, seconds=600.0):
    said = []
    moved, failed = hf.sweep([library / "movies", library / "tv"], apply, seconds, run=tools, out=said.append)
    return moved, failed, said


def away(library, *parts):
    return library.joinpath("data", "quarantine", "human-first", *parts)


# --- what moves ------------------------------------------------------------------

def test_a_transcript_beside_a_video_with_its_own_english_subtitle_moves_away(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    moved, failed, said = run(library, Tools({"Show - S01E01.mkv": [track(frames=380)]}))
    assert (moved, failed) == (1, 0)
    assert not transcript.exists()
    kept = away(library, "tv", "Show", "Season 01", "Show - S01E01.en.srt")
    assert kept.read_text(encoding="utf-8") == srt(400, watermark=True)
    assert (library / "tv/Show/Season 01/Show - S01E01.mkv").exists()
    line = away(library, "moved.log").read_text(encoding="utf-8").rstrip("\n").split("\t")
    assert line[1:] == [str(transcript), str(kept)]
    assert "the video has its own en subtitle: 380 lines, the transcript 401" in said[0]
    assert said[-1].startswith("HUMAN FIRST: 1 transcript(s) moved away")


def test_listing_names_them_and_moves_nothing(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    moved, failed, said = run(library, Tools({"Show - S01E01.mkv": [track(frames=380)]}), apply=False)
    assert (moved, failed) == (1, 0)
    assert transcript.exists() and not away(library, "moved.log").exists()
    assert said[0].startswith(f"HUMAN FIRST: would move {transcript}")
    assert "1 transcript(s) would move" in said[-1]


def test_the_old_watermark_counts_and_so_does_a_count_tagged_by_language(library):
    old = "1\n00:00:00,000 --> 00:00:03,000\nBrought to you by Fine ChAInesium\n\n" + srt(100)
    transcript = episode(library, "Film", old, folder="movies/Film (2001)")
    moved, _failed, _said = run(library, Tools({"Film.mkv": [track(frames=90, key="NUMBER_OF_FRAMES-eng")]}))
    assert moved == 1 and not transcript.exists()
    assert away(library, "movies", "Film (2001)", "Film.en.srt").exists()


# --- what stays ------------------------------------------------------------------

def test_a_subtitle_people_put_beside_the_video_stays(library):
    theirs = episode(library, "Show - S01E01", srt(400))               # no watermark
    moved, _failed, said = run(library, Tools({"Show - S01E01.mkv": [track(frames=380)]}))
    assert moved == 0 and theirs.exists()
    assert "1 not PlexMind's own" in said[-1]


def with_markup(cues, marked, mark="- {line}"):
    """A watermarked subtitle of CUES lines, MARKED of them the way a subtitler writes them."""
    blocks = [WATERMARK]
    for index in range(cues):
        at = 10 + index * 3
        line = f"A line of the scene {index}."
        blocks.append(f"{index + 2}\n00:{at // 60:02d}:{at % 60:02d},000 --> 00:{at // 60:02d}:{at % 60:02d},900\n"
                      f"{mark.format(line=line) if index < marked else line}\n")
    return "\n".join(blocks)


@pytest.mark.parametrize("mark", ["- {line}", "<i>{line}</i>", "[door slams] {line}", "\u266a {line} \u266a", "MAN: {line}",
                                  "One\ntwo\nthree", "{line}".upper(), "(laughs) {line}", "\u2013 {line}"])
def test_what_subtitlers_add_is_counted_per_line(mark):
    text = with_markup(200, 4, mark.replace("{LINE}", "A LINE OF THE SCENE, SHOUTED"))
    assert hf.markup_share(text) == pytest.approx(4 / 200)
    assert hf.markup_share(srt(200, watermark=True)) == 0.0          # the watermark's own italics do not count
    assert hf.markup_share("") == 0.0


def test_letters_without_capitals_are_not_lines_in_capitals(library):
    # Chinese, Japanese, Korean and Arabic have no capitals. Every line of a transcript in those
    # letters counted as written in capitals, so the file was taken for people's work and stayed:
    # also a transcript that came out in the wrong language under an English name.
    chinese = srt(400, watermark=True, text="\u4e00\u53e5\u5c0f\u8bf4\u91cc\u7684\u53f0\u8bcd")
    assert hf.markup_share(chinese) == 0.0
    assert hf.markup_share(srt(400, watermark=True, text="\u0633\u0637\u0631 \u0645\u0646 \u0627\u0644\u0645\u0634\u0647\u062f")) == 0.0
    assert hf.markup_share(srt(400, watermark=True, text="A LINE OF THE SCENE, SHOUTED")) == 1.0
    transcript = episode(library, "Show - S01E01", chinese)
    moved, _failed, _said = run(library, Tools({"Show - S01E01.mkv": [track(frames=380)]}))
    assert moved == 1 and not transcript.exists()


def test_a_verdict_remembered_from_before_that_rule_is_looked_at_again(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True, text="\u4e00\u53e5\u5c0f\u8bf4\u91cc\u7684\u53f0\u8bcd"))
    state = hf.load_state()
    state["seen"][str(transcript)] = {"sigs": [hf.signature(transcript), hf.signature(transcript.with_name("Show - S01E01.mkv"))],
                                      "lang": "en", "share": 0.4, "why": hf.PEOPLE, "detail": hf.PEOPLE}
    hf.save_state(state)
    moved, _failed, _said = run(library, Tools({"Show - S01E01.mkv": [track(frames=380)]}))
    assert moved == 1 and not transcript.exists()


def test_a_watermarked_subtitle_that_people_wrote_stays(library):
    # The watermark job stamps every subtitle in the library, so the watermark alone does not make
    # a file PlexMind's. Dashes for a second speaker on 5% of the lines: a subtitler's work.
    theirs = episode(library, "Show - S01E01", with_markup(400, 20))
    almost = episode(library, "Show - S01E02", with_markup(400, 4))                  # 1%: still people's
    ours = episode(library, "Show - S01E03", with_markup(400, 3))                    # under 1%: a transcript
    tools = Tools({f"Show - S01E0{n}.mkv": [track(frames=380)] for n in (1, 2, 3)})
    moved, _failed, said = run(library, tools)
    assert moved == 1 and theirs.exists() and almost.exists() and not ours.exists()
    assert "2 with the watermark, but written by people" in said[-1]
    assert tools.count("probe") == 1                                                 # their videos are not even opened


@pytest.mark.parametrize("tracks", [
    [],                                                           # no subtitle inside at all
    [track(codec="hdmv_pgs_subtitle", frames=900)],               # pictures, not text
    [track(language="spa", frames=380)],                          # another language
    [track(frames=380, forced=1)],                                # forced lines only
    [track(frames=380, title="English [Forced]")],
    [track(frames=380, title="Director's Commentary")],
    [track(language="und", frames=380)],
])
def test_without_a_full_text_subtitle_in_that_language_inside_the_transcript_stays(library, tracks):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    moved, _failed, said = run(library, Tools({"Show - S01E01.mkv": tracks}))
    assert moved == 0 and transcript.exists()
    assert "1 no text subtitle of that language inside the video" in said[-1]


@pytest.mark.parametrize("theirs,ours,stays", [
    (30, 400, True),        # a track of signs or of the foreign lines: under 40% of the transcript
    (160, 399, False),      # 40% of the 400 lines (the watermark is one of them)
    (159, 399, True),
    (19, 30, True),         # under 20 lines is never a full subtitle
    (20, 30, False),
])
def test_a_short_track_does_not_stand_in_for_a_whole_transcript(library, theirs, ours, stays):
    transcript = episode(library, "Show - S01E01", srt(ours, watermark=True))
    moved, _failed, said = run(library, Tools({"Show - S01E01.mkv": [track(frames=theirs)]}))
    assert transcript.exists() is stays and moved == (0 if stays else 1)
    if stays:
        assert "1 the subtitle inside the video is not a full one" in said[-1]


def test_the_track_translation_would_read_is_the_one_that_is_judged(library):
    # Translation reads a plain track before an SDH one; a plain track of 30 lines is no stand-in.
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track(frames=420, title="SDH"), track(frames=30)]})
    assert run(library, tools)[0] == 0 and transcript.exists()
    # With the full one plain and the other SDH, it moves.
    other = episode(library, "Show - S01E02", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track(frames=420, title="SDH"), track(frames=30)],
                   "Show - S01E02.mkv": [track(frames=30, sdh=1), track(frames=420)]})
    assert run(library, tools)[0] == 1 and not other.exists() and transcript.exists()


def test_a_video_that_cannot_be_read_changes_nothing_and_is_looked_at_again(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    tools = Tools({})
    assert run(library, tools)[0] == 0 and transcript.exists()
    tools.tracks["Show - S01E01.mkv"] = [track(frames=380)]
    assert run(library, tools)[0] == 1 and not transcript.exists()


def test_only_the_plain_transcript_name_is_looked_at(library):
    sdh = episode(library, "Show - S01E01", srt(400, watermark=True), suffix=".en.sdh.srt")
    chinese = episode(library, "Show - S01E01", srt(400, watermark=True), suffix=".zh.srt")
    loose = library / "tv/Show/Season 01/Another - S01E09.en.srt"       # no video of that name
    loose.write_text(srt(400, watermark=True), encoding="utf-8")
    tools = Tools({"Show - S01E01.mkv": [track(frames=380)]})
    assert run(library, tools)[0] == 0
    assert sdh.exists() and chinese.exists() and loose.exists() and tools.calls == []


def test_a_track_that_is_signs_or_songs_by_its_title_is_not_the_dialogue(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track(codec="ass", frames=900, title="Signs & Songs"), track(codec="ass", frames=380, title="Dialogue", sdh=1)]})
    moved, _failed, said = run(library, tools)
    assert moved == 0 and transcript.exists()
    assert "1 the subtitle inside the video is not a full one" in said[-1]


# --- a track whose length the file does not give -----------------------------------

def test_the_busiest_five_minutes_of_a_transcript():
    starts = hf.cue_starts(srt(400, watermark=True))
    assert len(starts) == 401 and starts[:3] == [0.0, 10.0, 13.0]
    assert hf.busiest_window(starts) == (10, 100)                 # a line every three seconds
    quiet_then_busy = [5.0, 200.0] + [1000.0 + n for n in range(50)] + [3000.0]
    assert hf.busiest_window(quiet_then_busy) == (1000, 50)
    assert hf.busiest_window([]) == (0, 0)


def test_a_track_with_no_count_in_the_file_is_counted_in_the_transcripts_busiest_five_minutes(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track(language="spa", frames=300), track()]}, {"Show - S01E01.mkv": {1: 95}})
    moved, _failed, said = run(library, tools)
    assert moved == 1 and not transcript.exists()
    assert tools.count("window") == 1 and tools.asked == ["10%+300"]          # five minutes, not the whole video
    assert "95 lines in the transcript's busiest five minutes, the transcript 100" in said[0]


@pytest.mark.parametrize("theirs,stays", [(39, True), (40, False), (0, True)])
def test_too_few_lines_in_those_five_minutes_is_not_a_full_subtitle(library, theirs, stays):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track()]}, {"Show - S01E01.mkv": {0: theirs}})
    moved, _failed, said = run(library, tools)
    assert transcript.exists() is stays and moved == (0 if stays else 1)
    if stays:
        assert "1 the subtitle inside the video is not a full one" in said[-1]


def test_a_thin_transcript_is_not_compared_by_five_minutes(library):
    # 25 lines in all: nothing to compare a window with, and no count in the file.
    transcript = episode(library, "Show - S01E01", srt(24, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track()]}, {"Show - S01E01.mkv": {0: 25}})
    moved, _failed, said = run(library, tools)
    assert moved == 0 and transcript.exists() and tools.count("window") == 0
    assert "1 the transcript has too few lines to compare" in said[-1]


def test_a_window_that_cannot_be_read_changes_nothing_and_is_tried_again(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track()]})
    moved, _failed, said = run(library, tools)
    assert moved == 0 and transcript.exists() and "1 could not be read" in said[-1]
    tools.windows["Show - S01E01.mkv"] = {0: 95}
    assert run(library, tools)[0] == 1 and not transcript.exists()


def test_counting_waits_for_the_next_run_once_the_time_for_it_is_spent(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track()]}, {"Show - S01E01.mkv": {0: 95}})
    moved, _failed, said = run(library, tools, seconds=0)
    assert moved == 0 and transcript.exists() and tools.count("window") == 0
    assert "1 wait for the next run" in said[-1]
    assert run(library, tools)[0] == 1 and not transcript.exists()


def test_a_count_made_while_listing_is_not_made_again(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track()]}, {"Show - S01E01.mkv": {0: 95}})
    assert run(library, tools, apply=False)[0] == 1 and transcript.exists()
    assert run(library, tools, seconds=0)[0] == 1 and not transcript.exists()
    assert tools.count("window") == 1


# --- later runs --------------------------------------------------------------------

def test_what_stays_is_not_looked_at_again_until_it_changes(library):
    theirs = episode(library, "Show - S01E01", srt(400))
    short = episode(library, "Show - S01E02", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track(frames=380)], "Show - S01E02.mkv": [track(frames=30)]})
    run(library, tools)
    assert tools.count("probe") == 1                        # the one that is PlexMind's own
    _moved, _failed, said = run(library, tools)
    assert tools.count("probe") == 1
    assert "1 not PlexMind's own" in said[-1] and "1 the subtitle inside the video is not a full one" in said[-1]
    # The video is replaced by a file that carries the whole subtitle.
    (short.parent / "Show - S01E02.mkv").write_bytes(b"another, longer video file")
    tools.tracks["Show - S01E02.mkv"] = [track(frames=380)]
    assert run(library, tools)[0] == 1 and not short.exists() and theirs.exists()


def test_a_second_run_finds_nothing_more_to_move(library):
    episode(library, "Show - S01E01", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track(frames=380)]})
    assert run(library, tools)[0] == 1
    moved, failed, said = run(library, tools)
    assert (moved, failed) == (0, 0) and said == ["HUMAN FIRST: 0 transcript(s) moved away: the video has a subtitle of its own."]


# --- the translations made from the transcript ----------------------------------------

def test_translations_stay_and_the_local_models_are_noted_for_the_redo(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    folder = transcript.parent
    local = folder / "Show - S01E01.zh.srt"                 # follows the transcript cue for cue
    local.write_text(srt(400, watermark=True, text="一句台词"), encoding="utf-8")
    agent = folder / "Show - S01E01.es-MX.srt"
    agent.write_text(srt(400, watermark=True, text="Una frase"), encoding="utf-8")
    hf.redo.record(str(agent), "agent", "some model")
    people = folder / "Show - S01E01.fr.srt"                # timed by people: not a translation of it
    people.write_text(srt(300, shift=1, text="Une phrase"), encoding="utf-8")
    moved, _failed, said = run(library, Tools({"Show - S01E01.mkv": [track(frames=380)]}))
    assert moved == 1 and local.exists() and agent.exists() and people.exists()
    assert "1 translation(s) made from it noted for the redo" in said[0]
    assert hf.redo.known_local(str(local))
    assert hf.redo.made_by(str(local))["note"] == hf.NOTE
    assert hf.redo.made_by(str(agent))["by"] == "agent"
    assert hf.redo.made_by(str(people)) is None
    # A redo now makes the local model's translation again from the subtitle people made,
    # whose lines are timed otherwise.
    human = library / "human.en.srt"
    human.write_text(srt(380, shift=1), encoding="utf-8")
    assert hf.redo.why_not(str(human), str(local)) == ""
    assert hf.redo.why_not(str(human), str(agent)) == "already made by the agent"


def test_listing_notes_no_translation(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    local = transcript.parent / "Show - S01E01.zh.srt"
    local.write_text(srt(400, watermark=True, text="一句台词"), encoding="utf-8")
    run(library, Tools({"Show - S01E01.mkv": [track(frames=380)]}), apply=False)
    assert hf.redo.made_by(str(local)) is None


# --- beside a translation (SIDE_BY_SIDE_JOBS) -------------------------------------------

def test_a_video_that_is_being_translated_waits_for_the_next_run(library, monkeypatch):
    busy = episode(library, "Show - S01E01", srt(400, watermark=True))
    free = episode(library, "Show - S01E02", srt(400, watermark=True))
    local = busy.parent / "Show - S01E01.zh.srt"            # made from the transcript, and being made again right now
    local.write_text(srt(400, watermark=True, text="一句台词"), encoding="utf-8")
    tools = Tools({"Show - S01E01.mkv": [track(frames=380)], "Show - S01E02.mkv": [track(frames=380)]})
    translating, asked = {"Show - S01E01"}, []

    @contextmanager
    def claim(base):
        asked.append(Path(base))
        yield Path(base).name not in translating

    monkeypatch.setattr(hf.video_claims, "claim", claim)
    # Listing moves nothing, so it asks for no video.
    assert run(library, tools, apply=False)[0] == 2 and asked == []
    moved, failed, said = run(library, tools)
    assert (moved, failed) == (1, 0) and busy.exists() and not free.exists()
    assert asked == [busy.parent / "Show - S01E01", free.parent / "Show - S01E02"]
    assert "1 being translated right now (looked at again on the next run)" in said[-1]
    assert not any(str(busy) in line for line in said[:-1])
    assert hf.redo.made_by(str(local)) is None              # nothing is noted for a transcript that stayed
    assert str(busy) not in away(library, "moved.log").read_text(encoding="utf-8")
    # The translation is done with it.
    translating.clear()
    moved, failed, said = run(library, tools)
    assert (moved, failed) == (1, 0) and not busy.exists()
    assert hf.redo.known_local(str(local))


@pytest.mark.skipif(os.name != "posix", reason="claims are file locks of the container the jobs run in")
def test_the_claim_another_job_holds_is_the_one_that_is_asked_for(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track(frames=380)]})
    with hf.video_claims.claim(str(transcript.parent / "Show - S01E01")) as theirs:
        assert theirs
        moved, failed, said = run(library, tools)
        assert (moved, failed) == (0, 0) and transcript.exists()
        assert "1 being translated right now" in said[-1]
    assert run(library, tools)[0] == 1 and not transcript.exists()


# --- putting them back ---------------------------------------------------------------

def test_a_transcript_put_back_is_left_alone_from_then_on(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    other = episode(library, "Show - S01E02", srt(400, watermark=True))
    tools = Tools({"Show - S01E01.mkv": [track(frames=380)], "Show - S01E02.mkv": [track(frames=380)]})
    assert run(library, tools)[0] == 2
    said = []
    assert hf.restore([str(transcript)], out=said.append) == 0
    assert transcript.read_text(encoding="utf-8") == srt(400, watermark=True) and not other.exists()
    assert said[-1] == "HUMAN FIRST: 1 transcript(s) put back; they are left alone from now on."
    moved, _failed, summary = run(library, tools)
    assert moved == 0 and transcript.exists() and "1 put back by hand" in summary[-1]
    # Without names, everything that is still away comes back.
    assert hf.restore([], out=said.append) == 0 and other.exists()


def test_putting_back_says_what_it_cannot_do(library):
    transcript = episode(library, "Show - S01E01", srt(400, watermark=True))
    said = []
    assert hf.restore([], out=said.append) == 0 and said == ["HUMAN FIRST: nothing was moved away."]
    run(library, Tools({"Show - S01E01.mkv": [track(frames=380)]}))
    transcript.write_text("something else took its place", encoding="utf-8")
    assert hf.restore([str(transcript), str(transcript) + ".nope"], out=said.append) == 2
    assert transcript.read_text(encoding="utf-8") == "something else took its place"
    assert away(library, "tv", "Show", "Season 01", "Show - S01E01.en.srt").exists()


# --- when a move fails ------------------------------------------------------------------

def test_a_transcript_that_cannot_be_moved_is_reported_and_the_others_still_move(library, monkeypatch):
    stuck = episode(library, "Show - S01E01", srt(400, watermark=True))
    fine = episode(library, "Show - S01E02", srt(400, watermark=True))
    real = hf.shutil.move

    def move(source, target):
        if source == str(stuck):
            raise PermissionError("read-only")
        return real(source, target)

    monkeypatch.setattr(hf.shutil, "move", move)
    tools = Tools({"Show - S01E01.mkv": [track(frames=380)], "Show - S01E02.mkv": [track(frames=380)]})
    moved, failed, said = run(library, tools)
    assert (moved, failed) == (1, 1) and stuck.exists() and not fine.exists()
    assert any(line.startswith(f"HUMAN FIRST: could not move {stuck}: PermissionError") for line in said)


# --- the command ----------------------------------------------------------------------

def test_the_command_line(library, capsys, monkeypatch):
    episode(library, "Show - S01E01", srt(400))
    assert hf.main(["human_first.py"]) == 2
    assert hf.main(["human_first.py", "apply", str(library / "nowhere")]) == 2
    assert hf.main(["human_first.py", "list", "--seconds", "soon", str(library / "tv")]) == 2
    capsys.readouterr()
    # A library folder that is not there is passed over; the other is walked.
    assert hf.main(["human_first.py", "list", "--seconds", "5", str(library / "nowhere"), str(library / "tv")]) == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed[-1] == "TOTAL:0" and "1 not PlexMind's own" in printed[-2]
    monkeypatch.setenv("TRANSCRIPTION_LANGUAGE", "fr")
    assert hf.language() == "fr"
    monkeypatch.setenv("HUMAN_FIRST_MIN_SHARE", "plenty")
    assert hf.min_share() == 0.4
