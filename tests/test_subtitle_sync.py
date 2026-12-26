import importlib.util
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("subtitle_sync", ROOT / "scripts" / "subtitle_sync.py")
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

LINES = [
    "I need you to look at the patient in room four right now",
    "Why does everyone keep asking me about the coffee machine",
    "Turk and I have been best friends since college you know",
    "Doctor Cox wants the chart before the morning rounds start",
    "The janitor took my shoe again and hid it somewhere strange",
    "Elliot keeps saying she is fine but she is clearly not fine",
    "We should order pizza for the whole floor tonight after work",
    "Carla told me the surgery went well and the family is happy",
]


def episode(duration=1300, every=6.0):
    """A subtitle with a distinct line every few seconds, unevenly spaced like real dialogue."""
    cues, t, n = [], 2.0, 0
    while t < duration - 10:
        text = f"{LINES[n % len(LINES)]} number {n} {chr(97 + n % 26)}word{n}"
        cues.append({"start": t, "end": t + 2.5, "text": text})
        t, n = t + every + (n * 7919 % 13) * 0.37 - 2.0, n + 1
    return cues


def heard(cues, start, length=sync.WINDOW_SECONDS, offset=lambda t: 0.0):
    """What Whisper would hear in a window when the subtitle is OFFSET from the audio."""
    segments = []
    for c in cues:
        spoken = c["start"] - offset(c["start"])
        if start <= spoken < start + length:
            segments.append({"start": spoken - start, "text": c["text"]})
    return segments


def windows_for(cues, offset=lambda t: 0.0, duration=1300):
    starts = [duration * p for p in sync.WINDOW_POSITIONS]
    return sync.speech_windows(cues, [(s, heard(cues, s, offset=offset)) for s in starts])


def test_in_sync_subtitle_is_ok():
    assert sync.verdict(windows_for(episode()))["verdict"] == "ok"


def test_constant_offset_is_a_shift_and_the_fix_undoes_it():
    cues = episode()
    result = sync.verdict(windows_for(cues, offset=lambda t: 31.0))
    assert result["verdict"] == "shifted" and abs(result["a"] - 31.0) < 0.5
    fixed = sync.transform(cues, result["a"], result["b"])
    assert sync.verdict(windows_for(fixed, offset=lambda t: 31.0 - 31.0))["verdict"] in ("ok", "shifted")


def test_frame_rate_drift_is_a_stretch():
    rate = 25 / 23.976 - 1   # a 25 fps subtitle on a 23.976 fps video
    result = sync.verdict(windows_for(episode(), offset=lambda t: 1.5 + rate * t))
    assert result["verdict"] == "stretched"
    assert abs(result["b"] - rate) < 0.003


def test_offsets_that_jump_mean_another_cut():
    jumps = lambda t: -32.0 if t < 400 else (12.0 if t < 900 else 40.0)
    assert sync.verdict(windows_for(episode(), offset=jumps))["verdict"] == "different_cut"


def test_subtitle_text_that_matches_nothing_said_is_another_cut():
    cues = episode()
    other = [{"start": s["start"], "text": f"completely unrelated dialogue line here {i} blah{i} words{i}"}
             for i, s in enumerate(heard(cues, 156)) for s in [s]]
    windows = sync.speech_windows(cues, [(156, other), (650, other), (1105, other)])
    assert sync.verdict(windows)["verdict"] == "different_cut"


def test_too_little_speech_is_inconclusive():
    windows = [{"t": 100, "speech": 2, "diffs": [0.1, 0.2]}, {"t": 600, "speech": 1, "diffs": [0.1]},
               {"t": 1000, "speech": 0, "diffs": []}]
    assert sync.verdict(windows)["verdict"] == "inconclusive"


def test_a_spanish_subtitle_is_checked_against_a_verified_english_one():
    english = episode()
    spanish = [{**c, "start": c["start"] + 4.0, "end": c["end"] + 4.0, "text": "hola"} for c in english]
    result = sync.verdict(sync.timeline_windows(spanish, english, 1300))
    assert result["verdict"] == "shifted" and abs(result["a"] - 4.0) < 0.3
    assert sync.verdict(sync.timeline_windows(english, english, 1300))["verdict"] == "ok"


def test_srt_round_trip_and_chinese_tokens():
    cues = sync.parse_srt("1\n00:00:01,500 --> 00:00:03,000\n<i>Hello</i> there\nfriend\n\n2\n00:01:00,000 --> 00:01:02,250\n你好嗎我很好謝謝\n")
    assert cues[0]["start"] == 1.5 and cues[1]["end"] == 62.25 and cues[0]["text"] == "<i>Hello</i> there\nfriend"
    assert len(sync.tokens("你好嗎我很好謝謝")) >= 3
    assert sync._stamp(3725.5) == "01:02:05,500"


def test_subtitle_names_are_read_and_others_skipped():
    with tempfile.TemporaryDirectory() as tmp:
        d = Path(tmp)
        video = d / "Show - S01E01.mkv"
        video.write_bytes(b"")
        for name in ("Show - S01E01.en.srt", "Show - S01E01.en.hi.srt", "Show - S01E01.es-MX.srt",
                     "Show - S01E01.ai.srt", "Show - S01E01.en.forced.srt", "Show - S01E01.Part2.en.srt",
                     "Show - S01E01.srt"):
            (d / name).write_text("x")
        found = {p.name: (lang, flags) for p, lang, flags in sync.subtitle_files(video)}
        assert found["Show - S01E01.en.srt"] == ("en", set())
        assert found["Show - S01E01.en.hi.srt"] == ("en", {"hi"})
        assert found["Show - S01E01.es-MX.srt"][0] == "es"
        assert "Show - S01E01.ai.srt" not in found and "Show - S01E01.en.forced.srt" not in found
        assert "Show - S01E01.Part2.en.srt" not in found  # "part2" is not a language
        assert "Show - S01E01.srt" not in found           # no language: nothing to check it against


def test_cheap_flags_find_scrubs_like_files():
    cues = [{"start": 1, "end": 3, "text": "a"}, {"start": 1200, "end": 1230, "text": "b"}]
    info = {"duration": 1216, "audio": [{"index": 1, "lang": "de", "default": True}, {"index": 2, "lang": "en", "default": False}]}
    flags = sync.cheap_flags(cues, info)
    assert "runs past the end of the video" in flags
    assert "default audio is de, not English" in flags
    assert sync.cheap_flags(cues[:1] + [{"start": 1100, "end": 1110, "text": "c"}],
                            {"duration": 1216, "audio": [{"index": 1, "lang": "en", "default": True}]}) == []


@pytest.fixture
def library(tmp_path):
    media, data = tmp_path / "tv", tmp_path / "data"
    media.mkdir(); data.mkdir()
    with patch.object(sync, "DATA_DIR", data), patch.object(sync, "STATE_FILE", data / "subtitle_sync.json"), \
            patch.object(sync, "SETTINGS_FILE", data / "subtitle_sync_settings.json"), \
            patch.object(sync, "QUARANTINE", data / "quarantine"), \
            patch.dict(os.environ, {"MOVIE_DIR": str(tmp_path / "movies"), "TV_DIR": str(media),
                                    "TARGET_LANGUAGES": "zh,es-MX", "SUBTITLE_SYNC": "fix",
                                    "VIDEO_CLAIM_DIR": str(tmp_path / "claims"), "SIDE_BY_SIDE_JOBS": "1"}), \
            patch.object(sync, "refresh_plex", lambda changed: None):
        (tmp_path / "movies").mkdir()
        yield media, data


def write(path, cues):
    sync.write_srt(path, cues) if path.exists() else (path.write_text("x"), sync.write_srt(path, cues))


def fake_audio(cues, offset, default="en"):
    """An English track (index 2) and a German one (index 1); DEFAULT plays first."""
    info = {"duration": 1300.0, "audio": [{"index": 1, "lang": "de", "default": default == "de"},
                                          {"index": 2, "lang": "en", "default": default == "en"}]}

    def transcribe(video, track, start, lang):
        assert track == 2 and lang == "en"   # always the English track for an English subtitle
        return heard(cues, start, offset=offset)
    return info, transcribe


def test_scan_retimes_a_shifted_subtitle_and_plexminds_translation(library):
    media, data = library
    cues = episode()
    video = media / "Show - S01E01.mkv"; video.write_bytes(b"v")
    write(media / "Show - S01E01.en.srt", cues)
    zh = [{**c, "text": "中文字幕 PlexMind"} for c in cues]
    write(media / "Show - S01E01.zh.srt", zh)
    info, transcribe = fake_audio(cues, lambda t: 12.0)
    with patch.object(sync, "probe", lambda v: info), patch.object(sync, "transcribe_window", transcribe):
        assert sync.scan(str(data / "list"), None) == 0
    en_after = {c["text"]: c["start"] for c in sync.parse_srt((media / "Show - S01E01.en.srt").read_text())}
    zh_after = sync.parse_srt((media / "Show - S01E01.zh.srt").read_text())
    assert abs(en_after[cues[10]["text"]] - (cues[10]["start"] - 12.0)) < 0.5
    assert len(zh_after) == len(en_after)
    assert abs(zh_after[-1]["start"] - (cues[-1]["start"] - 12.0)) < 0.5
    assert len(list((data / "quarantine" / "sync-backups").rglob("*.srt"))) == 2   # originals kept
    state = json.loads((data / "subtitle_sync.json").read_text())
    assert state["subtitles"][str(media / "Show - S01E01.en.srt")]["action"] == "retimed"
    assert (data / "list").read_text() == ""


def test_scan_replaces_another_cut_and_sends_it_for_transcription(library):
    media, data = library
    cues = episode()
    video = media / "Show - S01E02.mkv"; video.write_bytes(b"v")
    write(media / "Show - S01E02.en.srt", cues)
    write(media / "Show - S01E02.zh.srt", [{**c, "text": "譯文 PlexMind"} for c in cues])
    write(media / "Show - S01E02.fr.srt", [{**c, "text": "bonjour"} for c in cues])
    jumps = lambda t: -32.0 if t < 400 else (12.0 if t < 900 else 40.0)
    info, transcribe = fake_audio(cues, jumps)
    with patch.object(sync, "probe", lambda v: info), patch.object(sync, "transcribe_window", transcribe):
        sync.scan(str(data / "list"), None)
    assert not (media / "Show - S01E02.en.srt").exists()
    assert not (media / "Show - S01E02.zh.srt").exists()          # translation redoes it
    assert (media / "Show - S01E02.fr.srt").exists()              # PlexMind cannot make French: kept
    assert (data / "list").read_text().strip() == str(video)
    assert len(list((data / "quarantine" / "sync-replaced").rglob("*.srt"))) == 2


def test_a_subtitle_of_a_video_that_is_being_translated_is_left_and_checked_again(library):
    media, data = library
    cues = episode()
    video = media / "Show - S01E09.mkv"; video.write_bytes(b"v")
    en, zh = media / "Show - S01E09.en.srt", media / "Show - S01E09.zh.srt"
    write(en, cues)
    write(zh, [{**c, "text": "中文字幕 PlexMind"} for c in cues])
    before = en.read_text(encoding="utf-8"), zh.read_text(encoding="utf-8")
    info, transcribe = fake_audio(cues, lambda t: 12.0)
    translating, asked = [True], []

    @contextmanager
    def claim(base):
        asked.append(Path(base))
        yield not translating[0]

    with patch.object(sync, "probe", lambda v: info), patch.object(sync, "transcribe_window", transcribe), \
            patch.object(sync.video_claims, "claim", claim):
        assert sync.scan(str(data / "list"), None) == 0
        assert asked == [video.with_suffix("")]
        assert (en.read_text(encoding="utf-8"), zh.read_text(encoding="utf-8")) == before
        assert not (data / "quarantine").exists()
        entry = json.loads((data / "subtitle_sync.json").read_text())["subtitles"][str(en)]
        assert entry["action"] == sync.BUSY and entry["sig"] is None and entry["verdict"] == "shifted"
        # The translation is done with the video: the next run checks the subtitle again and fixes it.
        translating[0] = False
        assert sync.scan(str(data / "list"), None) == 0
    after = {c["text"]: c["start"] for c in sync.parse_srt(en.read_text(encoding="utf-8"))}
    assert abs(after[cues[10]["text"]] - (cues[10]["start"] - 12.0)) < 0.5
    assert json.loads((data / "subtitle_sync.json").read_text())["subtitles"][str(en)]["action"] == "retimed"
    assert len(list((data / "quarantine" / "sync-backups").rglob("*.srt"))) == 2


def test_a_report_asks_for_no_video(library):
    media, data = library
    (data / "subtitle_sync_settings.json").write_text('{"mode": "report"}')
    cues = episode()
    (media / "Show - S01E10.mkv").write_bytes(b"v")
    write(media / "Show - S01E10.en.srt", cues)
    info, transcribe = fake_audio(cues, lambda t: 20.0)

    @contextmanager
    def claim(base):
        raise AssertionError("a report changes no file, so it needs no claim")
        yield

    with patch.object(sync, "probe", lambda v: info), patch.object(sync, "transcribe_window", transcribe), \
            patch.object(sync.video_claims, "claim", claim):
        sync.scan(None, None)
    assert sync.summary()["problems"][0]["action"] == "reported"


def test_report_mode_changes_no_files(library):
    media, data = library
    (data / "subtitle_sync_settings.json").write_text('{"mode": "report"}')
    cues = episode()
    (media / "Show - S01E03.mkv").write_bytes(b"v")
    write(media / "Show - S01E03.en.srt", cues)
    before = (media / "Show - S01E03.en.srt").read_text()
    info, transcribe = fake_audio(cues, lambda t: 20.0)
    with patch.object(sync, "probe", lambda v: info), patch.object(sync, "transcribe_window", transcribe):
        sync.scan(None, None)
    assert (media / "Show - S01E03.en.srt").read_text() == before
    summary = sync.summary()
    assert summary["mode"] == "report" and summary["counts"]["shifted"] == 1
    assert summary["problems"][0]["action"] == "reported"


def test_checked_files_are_not_checked_again_until_they_change(library):
    media, data = library
    cues = episode()
    (media / "Show - S01E04.mkv").write_bytes(b"v")
    write(media / "Show - S01E04.en.srt", cues)
    calls = []
    info, transcribe = fake_audio(cues, lambda t: 0.0)
    def counting(*args):
        calls.append(args)
        return transcribe(*args)
    with patch.object(sync, "probe", lambda v: info), patch.object(sync, "transcribe_window", counting):
        sync.scan(None, None)
        first = len(calls)
        sync.scan(None, None)
    assert first == 3 and len(calls) == 3


def test_plexminds_own_subtitles_are_not_checked(library):
    media, data = library
    (media / "Show - S01E05.mkv").write_bytes(b"v")
    write(media / "Show - S01E05.en.srt", [{"start": 1, "end": 2, "text": "Brought to you by PlexMind"}] + episode())
    with patch.object(sync, "probe", side_effect=AssertionError("no probe needed")), \
            patch.object(sync, "transcribe_window", side_effect=AssertionError("no GPU needed")):
        sync.scan(None, None)
    assert sync.summary()["counts"] == {"plexmind": 1}


def test_transcription_runs_the_check_and_retranscribes_ignoring_stale_plex_listings():
    script = (ROOT / "scripts" / "transcribe.sh").read_text(encoding="utf-8")
    assert "run_subtitle_sync" in script.split("# --- SUBTITLE SYNC CHECK ---")[1]
    assert script.rstrip().count("run_subtitle_sync") >= 3
    assert '[ "$SUB_SOURCE" = "Plex" ]' in script

def test_dashboard_reads_results_and_saves_the_setting(tmp_path):
    from fastapi.testclient import TestClient
    from app import main
    (tmp_path / "subtitle_sync.json").write_text(json.dumps({"subtitles": {
        "/media/tv/A.en.srt": {"verdict": "different_cut", "why": "another edit", "action": "replaced", "checked": 2, "lang": "en"},
        "/media/tv/B.en.srt": {"verdict": "ok", "checked": 1}}, "last_run": {"at": 1, "checked": 2, "left": 0}}))
    with patch.dict(os.environ, {"DATA_DIR": str(tmp_path)}), patch.object(main, "_API_KEY", "k"):
        client = TestClient(main.app)
        data = client.get("/api/subtitle-sync", headers={"X-API-Key": "k"}).json()
        assert data["counts"] == {"different_cut": 1, "ok": 1} and data["mode"] in ("fix", "report", "off")
        assert data["problems"][0]["action"] == "replaced"
        saved = client.post("/api/subtitle-sync/settings", json={"mode": "report"}, headers={"X-API-Key": "k"})
        assert saved.json()["mode"] == "report"
        assert json.loads((tmp_path / "subtitle_sync_settings.json").read_text()) == {"mode": "report"}
        assert client.post("/api/subtitle-sync/settings", json={"mode": "delete"}, headers={"X-API-Key": "k"}).status_code == 422

def test_a_window_slightly_over_a_second_is_still_in_sync():
    # The Gentlemen S01E06 on the real server: 1.0, -0.17, -0.05 s.
    windows = [{"t": 150, "speech": 10, "diffs": [1.02] * 5}, {"t": 650, "speech": 10, "diffs": [-0.17] * 5},
               {"t": 1100, "speech": 10, "diffs": [-0.05] * 5}]
    assert sync.verdict(windows)["verdict"] == "ok"


def test_inconclusive_windows_get_two_more_listens():
    cues = episode()
    calls = []
    info = {"duration": 1300.0, "audio": [{"index": 1, "lang": "en", "default": True}]}

    def transcribe(video, track, start, lang):
        calls.append(start)
        good = heard(cues, start, offset=lambda t: 20.0)
        if len(calls) <= 2:   # the first two windows: speech that matches no line (music, crosstalk)
            return [{"start": s["start"], "text": f"unrelated words heard here {n} zz{n} qq{n}"} for n, s in enumerate(good)]
        return good
    with patch.object(sync, "transcribe_window", transcribe):
        result = sync.check_one(Path("v.mkv"), Path("v.en.srt"), "en", cues, info, {})
    assert len(calls) == 5
    assert result["verdict"] == "shifted" and abs(result["a"] - 20.0) < 0.5

# --- the rules added after the first library runs (v1.0.3) -------------------

def _w(*offsets):
    return [{"t": 150 + 450 * i, "speech": 10, "diffs": [o] * 6} for i, o in enumerate(offsets)]


def test_one_part_out_of_step_is_reported_not_replaced():
    # Beavis and Butt-Head S01E13 and Below Deck on the server: a different cold open.
    assert sync.verdict(_w(-3.43, 0.0, 0.0))["verdict"] == "partly_off"
    assert sync.verdict(_w(0.38, -0.06, 4.7))["verdict"] == "partly_off"


def test_small_offsets_are_only_reported():
    for offsets in ((1.83, 0.31), (-1.41, -0.01), (-1.83, -0.12, 0.04), (1.19, -0.14, 0.94), (-1.99, -1.38)):
        assert sync.verdict(_w(*offsets))["verdict"] in ("slightly_off", "ok"), offsets


def test_real_drift_and_big_offsets_still_count():
    assert sync.verdict(_w(14.9, 56.0, 98.5))["verdict"] in ("stretched", "different_cut")   # The Rookie
    assert sync.verdict(_w(12.6, 12.5, 12.5))["verdict"] == "shifted"
    assert sync.verdict(_w(-33.35, -11.0, 11.06))["verdict"] == "stretched"                   # Scrubs S01E01


def test_nothing_changes_when_the_subtitle_may_be_for_the_default_audio(library):
    # SAKAMOTO DAYS / Scrubs: the default audio is not English; an English
    # subtitle off against the English dub may be right for the default audio.
    media, data = library
    cues = episode()
    (media / "Anime - S01E01.mkv").write_bytes(b"v")
    write(media / "Anime - S01E01.en.srt", cues)
    before = (media / "Anime - S01E01.en.srt").read_text()
    info, transcribe = fake_audio(cues, lambda t: 12.5, default="de")
    with patch.object(sync, "probe", lambda v: info), patch.object(sync, "transcribe_window", transcribe):
        sync.scan(str(data / "list"), None)
    assert (media / "Anime - S01E01.en.srt").read_text() == before
    assert sync.summary()["problems"][0]["action"].startswith("reported (the default audio is de")


def test_text_mismatch_with_several_audio_languages_is_not_replaced(library):
    media, data = library
    cues = episode()
    (media / "Show - S02E01.mkv").write_bytes(b"v")
    write(media / "Show - S02E01.en.srt", cues)
    info, _ = fake_audio(cues, lambda t: 0.0)
    unrelated = lambda video, track, start, lang: [{"start": i * 4.0, "text": f"something else entirely said here {i} xx{i} yy{i}"} for i in range(10)]
    with patch.object(sync, "probe", lambda v: info), patch.object(sync, "transcribe_window", unrelated):
        sync.scan(str(data / "list"), None)
    assert (media / "Show - S02E01.en.srt").exists()
    assert (data / "list").read_text() == ""


def test_retranscription_reads_its_whole_list_first():
    script = (ROOT / "scripts" / "transcribe.sh").read_text(encoding="utf-8")
    body = script.split("run_subtitle_sync() {", 1)[1].split("\n}\n", 1)[0]
    assert 'mapfile -t videos < "$list"' in body
    assert 'process_video "$video" < /dev/null' in body