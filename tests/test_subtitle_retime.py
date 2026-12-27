import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plexmind"))
spec =importlib.util.spec_from_file_location("subtitle_retime", ROOT / "scripts" / "subtitle_retime.py")
retime = importlib.util.module_from_spec(spec)
sys.modules["subtitle_retime"] = retime   # the API loads the same module
spec.loader.exec_module(retime)

NAMES = ("alpha", "bravo", "charlie", "delta", "echo", "foxtrot")


def code(n):
    return "".join("abcdefghij"[int(d)] for d in str(n))


def line(n, prefix=""):
    """A line of six words found nowhere else in the episode."""
    return " ".join(f"{prefix}{name}{code(n)}" for name in NAMES)


def episode(duration=1300, every=6.0, prefix=""):
    """The lines as they are spoken: one every few seconds, unevenly spaced like dialogue."""
    cues, t, n = [], 2.0, 0
    while t < duration - 10:
        cues.append({"start": round(t, 3), "end": round(t + 2.5, 3), "text": line(n, prefix)})
        t, n = t + every + (n * 7919 % 13) * 0.37 - 2.0, n + 1
    return cues


def heard(cues):
    """Whisper's word timestamps for those lines."""
    return [(word, c["start"] + 0.35 * k) for c in cues for k, word in enumerate(retime.spoken_tokens(c["text"]))]


def moved(cues, shift):
    """The subtitle of another release: every line SHIFT(t) away from the speech."""
    return [{**c, "start": shift(c["start"]), "end": shift(c["start"]) + c["end"] - c["start"]} for c in cues]


def worst(result, truth):
    by_text = {c["text"]: c["start"] for c in truth}
    return max(abs(c["start"] - by_text[c["text"]]) for c in result["cues"])


def test_a_subtitle_in_step_is_left_alone():
    cues = episode()
    result = retime.measure(cues, heard(cues))
    assert result["result"] == "in_step" and "cues" not in result


def test_a_late_subtitle_is_moved_back_and_an_early_one_forward():
    truth = episode()
    late = retime.measure(moved(truth, lambda t: t + 31.0), heard(truth))
    assert late["result"] == "retimed" and "31.0 s late throughout" in late["why"]
    assert worst(late, truth) < 0.05 and late["left_out"] == 0 and len(late["cues"]) == len(truth)
    early = retime.measure(moved(truth, lambda t: t + 20.0 - 32.0 if t > 0 else t), heard(truth))
    assert early["result"] == "retimed" and "12.0 s early throughout" in early["why"]
    assert worst(early, truth) < 0.05


def test_another_edit_is_moved_stretch_by_stretch():
    # A longer intro, then more after each ad break: the sync check called this "another cut".
    truth = episode()
    result = retime.measure(moved(truth, lambda t: t + 8 + 12 * (t > 400) + 13 * (t > 800)), heard(truth))
    assert result["result"] == "retimed" and "3 stretches" in result["why"] and "another edit" in result["why"]
    assert worst(result, truth) < 0.05 and len(result["cues"]) == len(truth)


def test_lines_for_a_recap_the_video_lacks_are_left_out():
    truth = episode()
    cut = next(c["start"] for c in truth if c["start"] > 300)
    subtitle = moved(truth, lambda t: t + 30 if t >= cut else t)
    recap = [{"start": cut + 3 + 4 * k, "end": cut + 5.5 + 4 * k, "text": line(k, prefix="recap")} for k in range(6)]
    subtitle = sorted(subtitle + recap, key=lambda c: c["start"])
    result = retime.measure(subtitle, heard(truth))
    assert result["result"] == "retimed" and result["left_out"] == 6
    assert not any("recap" in c["text"] for c in result["cues"])
    assert worst(result, truth) < 0.05 and len(result["cues"]) == len(truth)
    # Lines must not overlap after the move.
    assert all(a["end"] <= b["start"] + 0.001 for a, b in zip(result["cues"], result["cues"][1:]))


def test_another_frame_rate_is_rescaled():
    truth = episode()
    result = retime.measure(moved(truth, lambda t: t * 25 / 23.976 + 2), heard(truth))
    assert result["result"] == "retimed" and "frame rate" in result["why"]
    assert abs(result["drift"] - (23.976 / 25 - 1)) < 0.002
    assert worst(result, truth) < 0.15


def test_a_subtitle_for_another_episode_is_refused():
    result = retime.measure(episode(prefix="other"), heard(episode()))
    assert result["result"] == "refused" and "match what is said" in result["why"] and "cues" not in result


def test_a_subtitle_that_matches_only_the_start_of_the_video_is_refused():
    truth = episode()
    mixed = [c if c["start"] < 300 else {**c, "text": line(n, prefix="other")} for n, c in enumerate(truth)]
    result = retime.measure(moved(mixed, lambda t: t + 20), heard(truth))
    assert result["result"] == "refused" and "cues" not in result


def test_a_few_lines_slightly_off_are_not_worth_a_rewrite():
    truth = episode()
    result = retime.measure(moved(truth, lambda t: t + 1.5 if 600 < t < 650 else t), heard(truth))
    assert result["result"] == "in_step" and "except" in result["why"] and "cues" not in result


def test_a_subtitle_with_uneven_timing_of_its_own_is_never_restretched():
    # A machine transcript: every line a little off, by a different amount.
    truth = episode()
    uneven = [{**c, "start": c["start"] + ((n * 7919) % 13 - 6) * 0.45, "end": c["end"] + ((n * 7919) % 13 - 6) * 0.45}
              for n, c in enumerate(truth)]
    result = retime.measure(uneven, heard(truth))
    assert result["result"] in ("in_step", "refused") and "cues" not in result


def translated(cues, word="línea"):
    """Another translation of the same dialogue, as a download in a language
    the video has no audio for: no word in common, one line in ten joined to
    the one before, one in ten starting late, the rest a few frames either way."""
    out = []
    for n, c in enumerate(cues):
        kind = n * 7919 % 10
        if kind == 0 and out:
            out[-1]["end"] = round(c["end"] + 0.2, 3)
            continue
        late = 0.9 if kind == 1 else (n * 31 % 5 - 2) * 0.03
        out.append({"start": round(c["start"] + late, 3), "end": round(c["end"] + (n * 17 % 7 - 3) * 0.05, 3),
                    "text": f"{word} {n}"})
    return out


def another_episode():
    cues, t, n = [], 3.1, 0
    while t < 1290:
        cues.append({"start": round(t, 3), "end": round(t + 2.2, 3), "text": f"otra {n}"})
        t, n = t + 3.3 + (n * 104729 % 17) * 0.41, n + 1
    return cues


def test_a_download_in_another_language_is_lined_up_with_a_subtitle_in_step():
    truth = episode()
    spanish = translated(truth)
    late = retime.line_up(moved(spanish, lambda t: t + 46.9), truth, "Show.en.srt")
    assert late["result"] == "retimed" and late["follows"] == "Show.en.srt"
    assert "lined up with Show.en.srt by timing: 46.9 s late throughout" in late["why"]
    assert "lines start with one of its lines" in late["why"] and late["lined_up"] > 0.7
    assert worst(late, spanish) < 0.05 and late["left_out"] == 0 and len(late["cues"]) == len(spanish)
    early = retime.line_up(moved([c for c in spanish if c["start"] > 12.5], lambda t: t - 12.0), truth, "Show.en.srt")
    assert early["result"] == "retimed" and "12.0 s early throughout" in early["why"] and worst(early, spanish) < 0.05
    # In step already: nothing to write.
    same = retime.line_up(spanish, truth, "Show.en.srt")
    assert same["result"] == "in_step" and "within 0.0 s of Show.en.srt" in same["why"] and "cues" not in same


def test_lining_up_moves_another_edit_stretch_by_stretch_and_leaves_out_a_recap():
    truth = episode()
    spanish = translated(truth)
    result = retime.line_up(moved(spanish, lambda t: t + 8 + 12 * (t > 400) + 13 * (t > 800)), truth, "en.srt")
    assert result["result"] == "retimed" and "3 stretches" in result["why"] and "another edit" in result["why"]
    assert result["offsets"] == [-8.0, -20.0, -33.0]
    assert worst(result, spanish) < 0.05 and len(result["cues"]) == len(spanish)
    # A recap before the episode that this video does not have.
    recap = [{"start": 1.0 + 4 * k, "end": 3.5 + 4 * k, "text": f"recap {k}"} for k in range(8)]
    result = retime.line_up(recap + moved(spanish, lambda t: t + 40.0), truth, "en.srt")
    assert result["result"] == "retimed" and result["left_out"] == 8 and "8 line(s) for a part this video lacks" in result["why"]
    assert not any("recap" in c["text"] for c in result["cues"]) and worst(result, spanish) < 0.05
    assert all(a["end"] <= b["start"] + 0.001 for a, b in zip(result["cues"], result["cues"][1:]))


def test_lining_up_finds_another_frame_rate():
    truth = episode()
    spanish = translated(truth)
    result = retime.line_up(moved(spanish, lambda t: t * 25 / 23.976 + 2), truth, "en.srt")
    assert result["result"] == "retimed" and "frame rate" in result["why"]
    assert abs(result["drift"] - (23.976 / 25 - 1)) < 1e-6
    by_text = {c["text"]: c for c in spanish}
    assert max(abs(c["start"] - by_text[c["text"]]["start"]) for c in result["cues"]) < 0.1
    # Each line is as long as it was, at the video's speed.
    assert all(c["end"] > c["start"] for c in result["cues"])
    # A subtitle at the video's own speed is never rescaled, even one in pieces.
    pieces = retime.line_up(moved(spanish, lambda t: t + 2 + 1.5 * (t > 650)), truth, "en.srt")
    assert pieces["result"] == "retimed" and pieces["drift"] == 0 and worst(pieces, spanish) < 0.05


def test_a_subtitle_that_does_not_share_the_line_breaks_is_not_lined_up():
    truth = episode()
    # Another episode: its lines start where this one's do only by chance.
    other = retime.line_up(another_episode(), truth, "en.srt")
    assert other["result"] == "unmatched" and "too few of its lines start when a line of en.srt does" in other["why"]
    assert "cues" not in other
    assert retime.line_up(moved(another_episode(), lambda t: t * 25 / 23.976 + 7), truth, "en.srt")["result"] == "unmatched"
    # Timed on its own, every line off by a different amount.
    uneven = [{**c, "start": c["start"] + 31.7 + n % 3, "end": c["end"] + 31.7 + n % 3, "text": f"línea {n}"}
              for n, c in enumerate(truth)]
    assert retime.line_up(uneven, truth, "en.srt")["result"] == "unmatched"
    # A few forced lines are too little to go by.
    few = retime.line_up(moved(translated(truth)[:30], lambda t: t + 12), truth, "en.srt")
    assert few["result"] == "unmatched" and "too few lines" in few["why"]
    # The same dialogue for half the video only: half the lines have no place.
    half = retime.line_up(moved(translated(truth)[:90], lambda t: t + 12) + moved(another_episode()[100:], lambda t: t + 12),
                          truth, "en.srt")
    assert half["result"] in ("unmatched", "refused") and "cues" not in half


def test_the_watermark_and_the_reference_are_not_touched_by_lining_up():
    truth = episode()
    mark = {"start": 0.5, "end": 4.0, "text": "Brought to you by PlexMind", "fixed": True}
    reference = [dict(mark)] + [dict(c) for c in truth]
    before = [dict(c) for c in reference]
    spanish = translated(truth)
    result = retime.line_up([dict(mark)] + moved(spanish, lambda t: t + 46.9), reference, "en.srt")
    assert result["result"] == "retimed" and reference == before
    assert result["cues"][0]["start"] == 0.5 and result["cues"][0]["text"] == mark["text"]
    assert worst({"cues": result["cues"][1:]}, spanish) < 0.05


def test_a_line_at_a_break_goes_with_the_stretch_that_has_room_for_it():
    # Two stretches 2 s closer together in the video than in the subtitle, and
    # two lines in between that belong to neither by the fit.
    first = [{"start": 10.0 * k, "end": 10.0 * k + 2.5, "text": f"a{k}"} for k in range(11)]       # ...100-102.5
    between = [{"start": 103.2, "end": 106.2, "text": "g"}, {"start": 106.5, "end": 109.5, "text": "h"}]
    second = [{"start": 110.0 + 10.0 * k, "end": 112.5 + 10.0 * k, "text": f"b{k}"} for k in range(10)]
    model = {"drift": 0.0, "bounds": [110.0], "stretches": [{"offset": 4.0, "start": 0.0, "end": 100.0},
                                                            {"offset": 2.0, "start": 110.0, "end": 200.0}]}
    out, left_out = retime.apply(first + between + second, model)
    starts = {c["text"]: c["start"] for c in out}
    # "h" with the first stretch would end 1.5 s into the second: it goes with the second instead.
    assert left_out == 0 and starts["g"] == 107.2 and starts["h"] == 108.5 and starts["b0"] == 112.0
    assert all(a["end"] <= b["start"] + 0.001 for a, b in zip(out, out[1:]))
    # With 30 s missing from the video there is room with neither: left out, as before.
    model["stretches"][1]["offset"] = -26.0
    out, left_out = retime.apply(first + between + second, model)
    assert left_out == 2 and not any(c["text"] in "gh" for c in out)


def test_whisper_answers_are_read_with_or_without_word_timestamps():
    words, precise = retime.transcript_words({"words": [{"word": " Don't", "start": 1.5}, {"word": " stop.", "start": 2.0}]}, offset=600)
    assert words == [("don't", 601.5), ("stop", 602.0)] and precise
    words, precise = retime.transcript_words({"segments": [{"start": 0, "end": 2, "words": [{"word": "Hello", "start": 0.4}]}]})
    assert words == [("hello", 0.4)] and precise
    words, precise = retime.transcript_words({"segments": [{"start": 10, "end": 12, "text": "one two"}]})
    assert words == [("one", 10.0), ("two", 11.0)] and not precise


def test_sound_captions_speaker_labels_and_tags_are_not_speech():
    assert retime.spoken_tokens("<i>JAKE: I’m here.</i>\n[door slams] (sighs) ♪ la la la ♪") == ["i'm", "here"]
    assert retime.spoken_tokens("你好吗 ok") == ["你", "好", "吗", "ok"]


def test_the_audio_is_sent_in_chunks_and_a_stop_ends_it():
    sent = []

    def audio(_video, _track, start):
        sent.append(start)
        return b"x" * 5000 if start < 1300 else b""

    with patch.object(retime, "_audio", side_effect=audio), \
            patch.object(retime, "_whisper", return_value={"words": [{"word": "hello", "start": 1.0}]}):
        words, precise = retime.transcribe(Path("v.mkv"), 1, "en", 1300.0)
        assert words == [("hello", 1.0), ("hello", 601.0), ("hello", 1201.0)] and precise and sent == [0.0, 600.0, 1200.0]
        with pytest.raises(retime.Stopped):
            retime.transcribe(Path("v.mkv"), 1, "en", 1300.0, deadline=time.time() - 1)
    with patch.object(retime, "_audio", return_value=b""), pytest.raises(RuntimeError):
        retime.transcribe(Path("v.mkv"), 1, "en", 1300.0)   # not "nothing is said": the audio could not be read


def test_a_throttle_limit_holds_the_job_and_gives_up_like_the_other_jobs(tmp_path):
    class Guard:
        def __init__(self, lines):
            self.stdout, self.killed = iter(lines), False
        def poll(self):
            return 0
        def wait(self):
            return 0

    with patch.dict(os.environ, {"DATA_DIR": str(tmp_path)}), patch.dict(retime._THROTTLE, {"next": 0.0}):
        with patch.object(retime.subprocess, "Popen") as started:
            retime.throttle()                      # no limit configured: resource_guard.py is not run
            started.assert_not_called()
        with patch.dict(os.environ, {"THROTTLE_GPU_TEMP": "80"}):
            with patch.object(retime.subprocess, "Popen", return_value=Guard(["THROTTLE: holding: GPU 84 C\n", "THROTTLE: resuming\n"])) as started:
                retime.throttle()
                retime.throttle()                  # read at most every THROTTLE_CHECK_SECONDS
                assert started.call_count == 1 and started.call_args[0][0][1:] == [str(ROOT / "scripts" / "resource_guard.py"), "wait"]
            retime._THROTTLE["next"] = 0.0
            with patch.object(retime.subprocess, "Popen", return_value=Guard(["THROTTLE: giving up after 120 min: GPU 84 C\n"])):
                with pytest.raises(retime.Held):
                    retime.throttle()


def srt(cues):
    return "".join(f"{n}\n{retime.sync._stamp(c['start'])} --> {retime.sync._stamp(c['end'])}\n{c['text']}\n\n"
                   for n, c in enumerate(cues, 1))


@pytest.fixture
def library(tmp_path):
    media, data = tmp_path / "tv", tmp_path / "data"
    (tmp_path / "movies").mkdir()
    media.mkdir()
    data.mkdir()
    truth = episode()
    video = media / "Show - S01E01.mkv"
    video.write_bytes(b"v")
    late = moved(truth, lambda t: t + 31.0)
    mark = {"start": 0.5, "end": 4.0, "text": "Brought to you by PlexMind"}
    files = {
        "en": [mark] + late,                                              # a download, 31 s late
        "zh": [{**c, "text": f"第{n}行字幕"} for n, c in enumerate(late)],   # a translation of it
        "es": [{**c, "start": c["start"] + 0.7 + n % 3, "end": c["end"] + 0.7 + n % 3, "text": f"línea {n}"}
               for n, c in enumerate(late)],                              # another download, timed on its own
        "en.hi": truth,                                                   # in step already
    }
    for tag, cues in files.items():
        (media / f"Show - S01E01.{tag}.srt").write_text(srt(cues), encoding="utf-8", newline="\n")
    env = {"DATA_DIR": str(data), "TV_DIR": str(media), "MOVIE_DIR": str(tmp_path / "movies")}
    info = {"duration": 1300.0, "audio": [{"index": 1, "lang": "en", "default": True}]}
    with patch.dict(os.environ, env), patch.object(retime.sync, "probe", return_value=info), \
            patch.object(retime, "transcribe", return_value=(heard(truth), True)) as listened, \
            patch.object(retime.sync, "refresh_plex") as refreshed:
        yield {"media": media, "data": data, "video": video, "truth": truth, "listened": listened, "refreshed": refreshed,
               "sub": lambda tag: media / f"Show - S01E01.{tag}.srt"}


def test_a_run_rewrites_what_is_out_of_step_and_keeps_the_originals(library):
    before = {tag: library["sub"](tag).read_bytes() for tag in ("en", "zh", "es", "en.hi")}
    assert retime.enqueue([str(library["video"])]) == 1 and retime.enqueue([str(library["video"])]) == 0
    assert retime.run(None) == 0
    library["listened"].assert_called_once()   # one pass of Whisper for the two English subtitles

    english = retime.read_cues(library["sub"]("en"))
    assert english[0]["text"] == "Brought to you by PlexMind" and english[0]["start"] == 0.5   # the watermark stays put
    by_text = {c["text"]: c["start"] for c in library["truth"]}
    assert max(abs(c["start"] - by_text[c["text"]]) for c in english[1:]) < 0.05
    chinese = retime.read_cues(library["sub"]("zh"))
    assert [c["start"] for c in chinese] == [c["start"] for c in english[1:]]   # the translation followed
    assert library["sub"]("es").read_bytes() == before["es"] and library["sub"]("en.hi").read_bytes() == before["en.hi"]

    backups = sorted((library["data"] / "quarantine" / "retime-backups").rglob("*.srt"))
    assert [b.name for b in backups] == ["Show - S01E01.en.srt", "Show - S01E01.zh.srt"]
    assert backups[0].read_bytes() == before["en"] and backups[1].read_bytes() == before["zh"]
    assert (library["data"] / "quarantine" / "quarantine.log").read_text(encoding="utf-8").count("subtitle-retime-backup") == 2

    summary = retime.summary()
    results = {Path(r["file"]).name.split(".", 1)[1]: r for r in summary["results"]}
    assert results["en.srt"]["result"] == "retimed" and "31.0 s late" in results["en.srt"]["why"]
    assert results["zh.srt"]["result"] == "retimed" and "timed like Show - S01E01.en.srt" in results["zh.srt"]["why"]
    assert results["es.srt"]["result"] == "no_audio" and results["en.hi.srt"]["result"] == "in_step"
    assert summary["queue"] == [] and summary["last_run"]["retimed"] == 2 and summary["counts"]["retimed"] == 2
    library["refreshed"].assert_called_once_with({str(library["video"])})

    # A second run finds them in step and writes nothing.
    again = {tag: library["sub"](tag).read_bytes() for tag in ("en", "zh")}
    retime.enqueue([str(library["video"])])
    assert retime.run(None) == 0
    assert {tag: library["sub"](tag).read_bytes() for tag in ("en", "zh")} == again
    assert len(list((library["data"] / "quarantine" / "retime-backups").rglob("*.srt"))) == 2
    assert {r["result"] for r in retime.summary()["results"] if not r["file"].endswith(".es.srt")} == {"in_step"}


def test_looking_at_one_video_changes_nothing_without_apply(library):
    before = library["sub"]("en").read_bytes()
    records = retime.process_video(library["video"], write=False)
    assert {r["result"] for r in records} == {"would_retime", "in_step", "no_audio"}
    assert library["sub"]("en").read_bytes() == before and not (library["data"] / "quarantine").exists()


def test_a_run_lines_a_download_with_no_audio_up_with_the_subtitle_it_put_in_step(library):
    # Portuguese, 46.9 s late, with line breaks of its own; the video has English audio only.
    portuguese = translated(library["truth"], word="linha")
    library["sub"]("pt").write_text(srt(moved(portuguese, lambda t: t + 46.9)), encoding="utf-8", newline="\n")
    before = {tag: library["sub"](tag).read_bytes() for tag in ("pt", "es", "en.hi")}

    looked = {Path(r["file"]).name.split(".", 1)[1]: r for r in retime.process_video(library["video"], write=False)}
    assert looked["pt.srt"]["result"] == "would_retime" and library["sub"]("pt").read_bytes() == before["pt"]

    retime.enqueue([str(library["video"])])
    assert retime.run(None) == 0
    library["listened"].assert_called()
    by_text = {c["text"]: c["start"] for c in portuguese}
    written = retime.read_cues(library["sub"]("pt"))
    assert len(written) == len(portuguese) and max(abs(c["start"] - by_text[c["text"]]) for c in written) < 0.1
    # The Spanish one shares no line breaks with anything: still left alone, with the reason.
    assert library["sub"]("es").read_bytes() == before["es"] and library["sub"]("en.hi").read_bytes() == before["en.hi"]

    backups = sorted(b.name for b in (library["data"] / "quarantine" / "retime-backups").rglob("*.srt"))
    assert backups == ["Show - S01E01.en.srt", "Show - S01E01.pt.srt", "Show - S01E01.zh.srt"]
    kept = next((library["data"] / "quarantine" / "retime-backups").rglob("*.pt.srt"))
    assert kept.read_bytes() == before["pt"]

    summary = retime.summary()
    results = {Path(r["file"]).name.split(".", 1)[1]: r for r in summary["results"]}
    assert results["pt.srt"]["result"] == "retimed" and results["pt.srt"]["backup"] == str(kept)
    assert "lined up with Show - S01E01.en" in results["pt.srt"]["why"] and "46.9 s late throughout" in results["pt.srt"]["why"]
    assert "cues" not in results["pt.srt"] and "model" not in results["pt.srt"]
    assert results["es.srt"]["result"] == "no_audio" and "follows" not in results["es.srt"]
    assert "the video has no es audio, and too few of its lines start when a line of" in results["es.srt"]["why"]
    assert summary["last_run"]["retimed"] == 3 and summary["counts"] == {"retimed": 3, "in_step": 1, "no_audio": 1}

    # A second run finds it in step with the English subtitle and writes nothing.
    again = library["sub"]("pt").read_bytes()
    retime.enqueue([str(library["video"])])
    assert retime.run(None) == 0
    assert library["sub"]("pt").read_bytes() == again
    assert len(list((library["data"] / "quarantine" / "retime-backups").rglob("*.srt"))) == 3
    shown = next(r for r in retime.summary()["results"] if r["file"].endswith(".pt.srt"))
    assert shown["result"] == "in_step" and "within 0.0 s of Show - S01E01.en" in shown["why"]


def test_nothing_is_lined_up_with_a_subtitle_the_speech_did_not_confirm(library):
    # The English subtitles match nothing that is said: there is nothing in step to go by.
    portuguese = srt(moved(translated(library["truth"], word="linha"), lambda t: t + 46.9))
    library["sub"]("pt").write_text(portuguese, encoding="utf-8", newline="\n")
    library["listened"].return_value = (heard(episode(prefix="other")), True)
    retime.enqueue([str(library["video"])])
    assert retime.run(None) == 0
    results = {Path(r["file"]).name.split(".", 1)[1]: r for r in retime.summary()["results"]}
    assert results["en.srt"]["result"] == "refused" and results["en.hi.srt"]["result"] == "refused"
    assert results["pt.srt"]["result"] == "no_audio" and "no subtitle beside it is in step with the speech" in results["pt.srt"]["why"]
    assert library["sub"]("pt").read_text(encoding="utf-8") == portuguese
    assert not (library["data"] / "quarantine").exists()


def test_without_word_timestamps_nothing_is_written(library):
    before = library["sub"]("en").read_bytes()
    library["listened"].return_value = (heard(library["truth"]), False)
    retime.enqueue([str(library["video"])])
    assert retime.run(None) == 0
    assert library["sub"]("en").read_bytes() == before
    assert "word timestamps" in next(r for r in retime.summary()["results"] if r["file"].endswith(".en.srt"))["why"]


def test_a_subtitle_that_is_not_utf8_is_not_rewritten(library):
    latin = srt(moved(library["truth"], lambda t: t + 31.0)).replace("alpha", "café").encode("latin-1")
    library["sub"]("en").write_bytes(latin)
    retime.enqueue([str(library["video"])])
    retime.run(None)
    assert library["sub"]("en").read_bytes() == latin
    assert "UTF-8" in next(r for r in retime.summary()["results"] if r["file"].endswith(".en.srt"))["why"]


def test_a_stop_while_listening_leaves_the_video_queued_and_untouched(library):
    before = library["sub"]("en").read_bytes()
    library["listened"].side_effect = retime.Stopped()
    retime.enqueue([str(library["video"])])
    assert retime.run(None) == 0
    assert retime.pending() == [str(library["video"])] and library["sub"]("en").read_bytes() == before
    # Held by the throttle for too long: the same, and the run is reported as skipped (75).
    library["listened"].side_effect = retime.Held()
    assert retime.run(None) == 75
    assert retime.pending() == [str(library["video"])] and library["sub"]("en").read_bytes() == before


def test_one_bad_video_does_not_stop_the_run(library):
    other = library["media"] / "Other - S01E01.mkv"
    other.write_bytes(b"v")
    retime.enqueue([str(other), str(library["video"])])
    real = retime.process_video
    with patch.object(retime, "process_video", side_effect=lambda video, **kw: (_ for _ in ()).throw(OSError("boom"))
                      if video == other else real(video, **kw)):
        assert retime.run(None) == 2
    assert retime.pending() == [str(other)]   # still queued for another try
    assert retime.summary()["last_run"]["retimed"] == 2 and retime.summary()["last_run"]["errors"] == 1
    shown = next(r for r in retime.summary()["results"] if r["file"] == str(other))
    assert shown["result"] == "error" and shown["why"] == "OSError: boom"
    # The next try works: the error goes.
    with patch.object(retime, "process_video", return_value=[]):
        assert retime.run(None) == 0
    assert retime.pending() == [] and not any(r["result"] == "error" for r in retime.summary()["results"])


def test_out_of_time_leaves_the_queue_for_the_next_run(library):
    retime.enqueue([str(library["video"])])
    assert retime.run(time.time() + 60) == 0   # under two minutes left: do not start a video
    assert retime.pending() == [str(library["video"])]
    library["listened"].assert_not_called()


def test_the_queue_takes_videos_their_subtitles_and_what_the_sync_check_reported(library):
    assert retime.video_for(library["sub"]("en.hi")) == library["video"]
    assert retime.video_for(library["video"]) == library["video"]
    assert retime.video_for(library["media"] / "Nothing.en.srt") is None
    assert retime.inside_library(library["sub"]("en")) and not retime.inside_library(library["data"] / "x.srt")
    (library["data"] / "subtitle_sync.json").write_text(json.dumps({"subtitles": {
        str(library["sub"]("en")): {"verdict": "shifted", "video": str(library["video"])},
        str(library["sub"]("es")): {"verdict": "different_cut", "video": str(library["video"])},
        str(library["sub"]("en.hi")): {"verdict": "ok", "video": "/media/tv/Fine.mkv"},
        "/media/tv/Gone.en.srt": {"verdict": "shifted", "video": "/media/tv/Gone.mkv"}}}))
    assert retime.reported_videos() == [str(library["video"])]
    retime.enqueue(["/media/tv/A.mkv", "/media/tv/B.mkv"])
    retime.dequeue("/media/tv/A.mkv")
    assert retime.pending() == ["/media/tv/B.mkv"]
    retime.dequeue()
    assert retime.pending() == []
    assert not list(library["data"].glob("*.lock"))   # the queue lock is always released


def check_reports(library, *tags):
    (library["data"] / "subtitle_sync.json").write_text(json.dumps({"subtitles": {
        str(library["sub"](tag)): {"verdict": "different_cut", "video": str(library["video"])} for tag in tags}}))


def results_by_tag():
    return {Path(r["file"]).name.split(".", 1)[1]: r["result"] for r in retime.summary()["results"]}


def test_what_the_job_has_dealt_with_is_not_queued_again_until_something_beside_the_video_changes(library):
    video = str(library["video"])
    check_reports(library, "en", "es", "en.hi")
    assert retime.reported() == ([video], 0)          # nothing on record yet
    retime.enqueue([video])
    assert retime.run(None) == 0
    assert results_by_tag() == {"en.srt": "retimed", "zh.srt": "retimed", "es.srt": "no_audio", "en.hi.srt": "in_step"}
    # Re-timed, left alone, found in step: the check's verdicts are older than the job's.
    assert retime.reported() == ([], 1) and retime.reported_videos() == []
    assert retime.reported(again=True) == ([video], 0) and retime.reported_videos(again=True) == [video]

    # Another download takes a subtitle's place: listen again, and the answer is kept anew.
    library["sub"]("es").write_text(srt(library["truth"][:50]), encoding="utf-8", newline="\n")
    assert retime.reported() == ([video], 0)
    retime.enqueue([video])
    assert retime.run(None) == 0
    assert retime.reported() == ([], 1)
    # A subtitle that was not there before.
    library["sub"]("fr").write_text(srt(library["truth"]), encoding="utf-8", newline="\n")
    assert retime.reported() == ([video], 0)
    library["sub"]("fr").unlink()
    assert retime.reported() == ([], 1)
    # Another copy of the video.
    library["video"].write_bytes(b"another cut")
    assert retime.reported() == ([video], 0)


def test_a_refused_subtitle_is_not_listened_to_again_for_the_same_answer(library):
    video = str(library["video"])
    library["listened"].return_value = (heard(episode(prefix="other")), True)
    check_reports(library, "en", "es")
    retime.enqueue([video])
    assert retime.run(None) == 0
    assert results_by_tag()["en.srt"] == "refused" and results_by_tag()["es.srt"] == "no_audio"
    library["listened"].reset_mock()
    assert retime.reported() == ([], 1)
    assert retime.main(["subtitle_retime.py", "queue", "--reported"]) == 0 and retime.pending() == []
    library["listened"].assert_not_called()


def test_a_video_is_still_queued_when_one_of_its_reported_subtitles_is_not_dealt_with(library):
    video = str(library["video"])
    check_reports(library, "en", "es")
    # An error is not an answer: the video stays in the queue, and is reported again once the queue is cleared.
    retime.enqueue([video])
    with patch.object(retime, "process_video", side_effect=OSError("boom")):
        assert retime.run(None) == 2
    retime.dequeue()
    assert retime.reported() == ([video], 0)
    retime.enqueue([video])
    assert retime.run(None) == 0 and retime.reported() == ([], 1)
    # One of the two has no result on record.
    state = json.loads(retime.state_file().read_text(encoding="utf-8"))
    del state["results"][str(library["sub"]("es"))]
    retime.state_file().write_text(json.dumps(state), encoding="utf-8")
    assert retime.reported() == ([video], 0)
    # A record that cannot be read as one.
    state["results"][str(library["sub"]("es"))] = "refused"
    retime.state_file().write_text(json.dumps(state), encoding="utf-8")
    assert retime.reported() == ([video], 0)


def test_results_from_before_this_was_kept_go_by_when_the_files_were_written(library):
    video = str(library["video"])
    check_reports(library, "en", "es")
    retime.enqueue([video])
    assert retime.run(None) == 0
    state = json.loads(retime.state_file().read_text(encoding="utf-8"))
    assert all(len(record.pop("beside")) == 16 for record in state["results"].values())
    retime.state_file().write_text(json.dumps(state), encoding="utf-8")
    assert retime.reported() == ([], 1)              # nothing written since the job looked
    later = time.time() + 60
    os.utime(library["sub"]("zh"), (later, later))   # a subtitle the check did not report, written since
    assert retime.reported() == ([video], 0)
    for record in state["results"].values():
        record.pop("at")
    retime.state_file().write_text(json.dumps(state), encoding="utf-8")
    assert retime.reported() == ([video], 0)         # no time on record: listen


def test_the_command_line_says_what_it_left_out(library, capsys):
    check_reports(library, "en", "es")
    retime.enqueue([str(library["video"])])
    assert retime.run(None) == 0
    capsys.readouterr()
    assert retime.main(["subtitle_retime.py", "queue", "--reported"]) == 0
    said = capsys.readouterr().out
    assert "1 video(s) left out: the job has already dealt with their subtitles" in said and "--again" in said
    assert "Queued 0 video(s); 0 waiting." in said
    assert retime.main(["subtitle_retime.py", "queue", "--reported", "--again"]) == 0
    said = capsys.readouterr().out
    assert "left out" not in said and "Queued 1 video(s); 1 waiting." in said


def test_the_dashboard_is_told_what_was_left_out_and_one_row_can_still_be_tried(library):
    from fastapi.testclient import TestClient
    from app import main
    key, queue = {"X-API-Key": "k"}, "/api/subtitle-retime/queue"
    check_reports(library, "en", "es")
    retime.enqueue([str(library["video"])])
    assert retime.run(None) == 0
    with patch.object(main, "_API_KEY", "k"):
        client = TestClient(main.app)
        nothing = client.post(queue, json={"reported": True}, headers=key)
        assert nothing.status_code == 200
        assert (nothing.json()["added"], nothing.json()["left_out"], nothing.json()["queue"]) == (0, 1, [])
        row = client.post(queue, json={"files": [str(library["sub"]("es"))]}, headers=key).json()
        assert (row["added"], row["left_out"], row["queue"]) == (1, 0, [str(library["video"])])
        client.delete(queue, headers=key)
        again = client.post(queue, json={"reported": True, "again": True}, headers=key).json()
        assert (again["added"], again["left_out"]) == (1, 0)
        # Nothing reported at all is still an error, as before.
        client.delete(queue, headers=key)
        (library["data"] / "subtitle_sync.json").write_text(json.dumps({"subtitles": {}}))
        assert client.post(queue, json={"reported": True}, headers=key).status_code == 422
    page = (ROOT / "plexmind" / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert "data.left_out" in page and "Nothing to re-time." in page


def test_the_dashboard_queues_videos_and_reads_the_results(library):
    from fastapi.testclient import TestClient
    from app import main
    key = {"X-API-Key": "k"}
    with patch.object(main, "_API_KEY", "k"):
        client = TestClient(main.app)
        assert client.get("/api/subtitle-retime").status_code in (401, 403)
        assert client.get("/api/subtitle-retime", headers=key).json() == {"queue": [], "counts": {}, "results": [], "last_run": None}
        queued = client.post("/api/subtitle-retime/queue", json={"files": [str(library["sub"]("en"))]}, headers=key)
        assert queued.status_code == 200 and queued.json()["queue"] == [str(library["video"])] and queued.json()["added"] == 1
        outside = client.post("/api/subtitle-retime/queue", json={"files": [str(library["data"] / "subtitle_sync.json")]}, headers=key)
        assert outside.status_code == 422
        assert client.post("/api/subtitle-retime/queue", json={"files": ["../../etc/passwd"]}, headers=key).status_code == 422
        assert client.post("/api/subtitle-retime/queue", json={}, headers=key).status_code == 422
        (library["data"] / "subtitle_sync.json").write_text(json.dumps({"subtitles": {
            str(library["sub"]("es")): {"verdict": "different_cut", "video": str(library["video"])}}}))
        assert client.post("/api/subtitle-retime/queue", json={"reported": True}, headers=key).json()["added"] == 0
        assert client.delete("/api/subtitle-retime/queue", headers=key).json()["queue"] == []
        assert main._validate_script_job("retime") == "retime"


def test_the_job_is_wired_into_the_image_the_control_server_and_the_dashboard():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "scripts/retime.sh" in dockerfile and "scripts/subtitle_retime.py" in dockerfile
    control = (ROOT / "scripts" / "control_server.py").read_text(encoding="utf-8")
    assert '"cmd": ["/app/retime.sh"]' in control and '"retime": ("Subtitle Re-time"' in control
    script = (ROOT / "scripts" / "retime.sh").read_text(encoding="utf-8")
    assert "\r" not in script
    for lock in ("/tmp/subtitle_retime.lock", "plexmind_media_mutation.lock", "plexmind_gpu.lock"):
        assert f'acquire_lock "{lock}"' in script or f'acquire_lock "${{DATA_DIR}}/{lock}"' in script
    # The GPU is freed and Whisper started before the queue is worked; nothing starts for an empty queue.
    assert script.index('"$RETIME" pending') < script.index("release_llama_gpu") < script.index("start_docker_container") \
        < script.index('python3 "$RETIME" run')
    assert "stop_docker_container" in script.split("cleanup() {", 1)[1].split("\n}\n", 1)[0]
    page = (ROOT / "plexmind" / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert "/api/subtitle-retime/queue" in page and "/api/scripts/retime/start" in page and 'id="retime-reported"' in page
