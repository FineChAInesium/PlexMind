#!/usr/bin/env python3
"""
Subtitle sync check: do subtitles PlexMind did not make line up with the audio?

A downloaded subtitle can be timed for a different release of the same
episode: another intro, a different frame rate, or a different cut. Scrubs
was a German WEB release with English subtitles from another edit, 7-49 s off
and drifting, and the Chinese and Spanish translations copied that timing.

For each subtitle file beside a video that PlexMind did not write, this
transcribes three short windows (start, middle, end) of the audio track in
the subtitle's language with Whisper, matches the spoken lines to subtitle
lines by their words, and measures the offset at each window:

  ok              under MAX_OK_OFFSET everywhere
  shifted         the same offset everywhere          -> shift the subtitle
  stretched       an offset that grows evenly          -> rescale the subtitle
                  (a 25 vs 23.976 fps release)
  different_cut   offsets that disagree, or few lines  -> replace: quarantine it
                  match the speech                        and let Whisper redo it
  inconclusive    too little speech to tell            -> try again later

A subtitle in a language with no audio track (Spanish on an English show) is
compared with the cue timing of a verified subtitle for the same video
instead. A shift or rescale is applied to PlexMind's own translations of that
video too; a replacement quarantines them, so translation redoes them from
the new source. Originals always go to DATA_DIR/quarantine, never deleted.

  subtitle_sync.py scan [--retranscribe-file PATH] [--deadline EPOCH]
      Check unchecked or changed subtitles, most suspicious first, up to
      SUBTITLE_SYNC_MAX_PER_RUN; prints progress lines. Videos whose English
      subtitle was replaced are written to PATH for transcription.
  subtitle_sync.py summary
      Prints the saved results as JSON (for the dashboard).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import video_claims  # noqa: E402
from subtitle_tidy import LEGACY_WATERMARK  # noqa: E402

DATA_DIR = Path(os.getenv("DATA_DIR", "/app/data"))
STATE_FILE = DATA_DIR / "subtitle_sync.json"
SETTINGS_FILE = DATA_DIR / "subtitle_sync_settings.json"
QUARANTINE = DATA_DIR / "quarantine"
WHISPER_API_URL = os.getenv("WHISPER_API_URL", "http://whisper:9000/asr")
WATERMARK_SEARCH = (os.getenv("WATERMARK_SEARCH") or "PlexMind").strip().casefold()
VIDEO_EXTS = (".mkv", ".mp4", ".avi", ".mov", ".wmv", ".m4v")

MAX_OK_OFFSET = 1.0       # seconds: closer than this reads as in sync
MAX_FIT_ERROR = 1.0       # seconds a shift/stretch may miss any window by
SLIGHT_OFFSET = 2.5       # seconds: off by no more than this is reported, never changed
MIN_STRETCH = 0.0008      # smallest real frame-rate drift (24 vs 23.976 fps is 0.001)
WINDOW_SECONDS = 45
WINDOW_POSITIONS = (0.12, 0.50, 0.85)
EXTRA_POSITIONS = (0.30, 0.70)   # when the first three windows do not agree
SEARCH_SECONDS = 240      # how far from a spoken line its subtitle may sit
MIN_MATCH_TOKENS = 3
MATCH_OVERLAP = 0.6
MIN_LINES_PER_WINDOW = 3
MIN_SPEECH_LINES = 8      # below this across all windows: inconclusive
MISMATCH_RATE = 0.25      # fewer matched lines than this: wrong cut/episode
RECHECK_DAYS = 30         # inconclusive results are tried again after this

LANG3 = {"eng": "en", "spa": "es", "ger": "de", "deu": "de", "fre": "fr", "fra": "fr",
         "ita": "it", "por": "pt", "jpn": "ja", "kor": "ko", "zho": "zh", "chi": "zh",
         "rus": "ru", "dut": "nl", "nld": "nl", "swe": "sv", "nor": "no", "dan": "da",
         "fin": "fi", "pol": "pl", "tur": "tr", "ara": "ar", "hin": "hi", "heb": "he"}
FLAG_TOKENS = {"hi", "sdh", "cc", "forced", "default", "full"}


def log(message: str) -> None:
    print(message, flush=True)


def mode() -> str:
    """fix (default), report or off; the dashboard setting wins over the env."""
    try:
        saved = json.loads(SETTINGS_FILE.read_text()).get("mode")
    except (OSError, ValueError, AttributeError):
        saved = None
    value = (saved or os.getenv("SUBTITLE_SYNC") or "fix").strip().lower()
    return value if value in ("fix", "report", "off") else "fix"


def base_lang(code: str | None) -> str:
    code = (code or "").strip().lower().split("-")[0].split("_")[0]
    return LANG3.get(code, code)


# --- SRT ---------------------------------------------------------------------

_STAMP = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})")


def _seconds(stamp: str) -> float:
    h, m, s, ms = _STAMP.match(stamp.strip()).groups()
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def _stamp(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def parse_srt(text: str) -> list[dict]:
    cues = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")):
        lines = block.strip("\n").split("\n")
        for i, line in enumerate(lines[:2]):
            if "-->" in line:
                try:
                    start, end = (_seconds(part) for part in line.split("-->", 1))
                except (AttributeError, ValueError):
                    break
                cues.append({"start": start, "end": end, "text": "\n".join(lines[i + 1:])})
                break
    return cues


def write_srt(path: Path, cues: list[dict]) -> None:
    body = "".join(f"{n}\n{_stamp(c['start'])} --> {_stamp(c['end'])}\n{c['text']}\n\n"
                   for n, c in enumerate(cues, 1))
    temporary = path.with_name(path.name + ".sync.tmp")
    temporary.write_text(body, encoding="utf-8")
    shutil.copymode(path, temporary)
    os.replace(temporary, path)


def plain(text: str) -> str:
    return re.sub(r"<[^>]+>|\{[^}]*\}|\[[^\]]*\]|♪", " ", text)


def tokens(text: str) -> set[str]:
    """Words, or character pairs for scripts written without spaces."""
    text = plain(text).lower()
    cjk = re.findall(r"[぀-ヿ㐀-鿿가-힯]", text)
    if len(cjk) >= 4:
        return {a + b for a, b in zip(cjk, cjk[1:])}
    return {w for w in re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", text) if len(w) > 2}


def is_plexmind(text: str) -> bool:
    # The legacy "Brought to you by Fine ChAInesium" watermark counts too.
    return (bool(WATERMARK_SEARCH) and WATERMARK_SEARCH in text.casefold()) or bool(LEGACY_WATERMARK.search(text))


def transform(cues: list[dict], a: float, b: float) -> list[dict]:
    """Undo an offset of a + b*t seconds (t = speech time): t = (cue - a) / (1 + b)."""
    out = []
    for c in cues:
        start, end = (c["start"] - a) / (1 + b), (c["end"] - a) / (1 + b)
        if end <= 0:
            continue  # the line now falls before the video starts
        out.append({**c, "start": max(0.0, start), "end": end})
    return out


# --- verdicts ----------------------------------------------------------------

def window_offset(diffs: list[float]) -> float | None:
    """The window's offset, if enough lines agree on it."""
    if len(diffs) < MIN_LINES_PER_WINDOW:
        return None
    median = statistics.median(diffs)
    close = [d for d in diffs if abs(d - median) <= 1.5]
    return statistics.median(close) if len(close) >= max(MIN_LINES_PER_WINDOW, len(diffs) // 2) else None


def verdict(windows: list[dict]) -> dict:
    """windows: [{"t": seconds into the video, "speech": spoken lines heard,
    "diffs": subtitle minus speech time for each matched line}]."""
    speech = sum(w["speech"] for w in windows)
    matched = sum(len(w["diffs"]) for w in windows)
    good = [(w["t"], window_offset(w["diffs"])) for w in windows]
    good = [(t, o) for t, o in good if o is not None]
    offsets = [round(o, 2) for _, o in good]
    result = {"speech_lines": speech, "matched_lines": matched, "offsets": offsets}
    if speech < MIN_SPEECH_LINES:
        return {**result, "verdict": "inconclusive", "why": "too little speech to compare"}
    if len(good) < 2:
        if matched / speech < MISMATCH_RATE:
            return {**result, "verdict": "different_cut", "why": "the subtitle text does not match what is said"}
        return {**result, "verdict": "inconclusive", "why": "too few lines agreed on an offset"}
    absolute = [abs(o) for _, o in good]
    # Whisper's line starts wobble by a few tenths of a second: one window at
    # up to 1.5 s is still in sync when the windows average under 0.6 s.
    if max(absolute) <= MAX_OK_OFFSET or (max(absolute) <= 1.5 and statistics.mean(absolute) <= 0.6):
        return {**result, "verdict": "ok"}
    spread = max(o for _, o in good) - min(o for _, o in good)
    # Under SLIGHT_OFFSET everywhere: noticeable at most; never worth rewriting.
    if max(absolute) <= SLIGHT_OFFSET and spread <= SLIGHT_OFFSET:
        return {**result, "verdict": "slightly_off", "why": f"within {max(absolute):.1f} s"}
    if spread <= MAX_FIT_ERROR:
        a = statistics.mean(o for _, o in good)
        return {**result, "verdict": "shifted", "a": round(a, 3), "b": 0.0,
                "why": f"{abs(a):.1f} s {'late' if a > 0 else 'early'} throughout"}
    # In sync in most places but not one: another intro, recap or ending,
    # not another cut. The rest of the subtitle is right; leave it.
    in_sync = sum(1 for o in absolute if o <= MAX_OK_OFFSET)
    if in_sync >= 2 or (in_sync == 1 and len(good) == 2):
        return {**result, "verdict": "partly_off",
                "why": f"in sync except around {int(next(t for t, o in good if abs(o) > MAX_OK_OFFSET) // 60)} min"}
    if len(good) >= 3:
        ts, os_ = [t for t, _ in good], [o for _, o in good]
        mt, mo = statistics.mean(ts), statistics.mean(os_)
        var = sum((t - mt) ** 2 for t in ts)
        b = sum((t - mt) * (o - mo) for t, o in good) / var if var else 0.0
        a = mo - b * mt
        if MIN_STRETCH <= abs(b) < 0.1 and max(abs(a + b * t - o) for t, o in good) <= MAX_FIT_ERROR:
            return {**result, "verdict": "stretched", "a": round(a, 3), "b": round(b, 6),
                    "why": f"drifts {b * 3600:+.0f} s per hour (a different frame rate)"}
    return {**result, "verdict": "different_cut", "why": "the offset changes from scene to scene (another edit)"}

def speech_windows(cues: list[dict], segments_by_window: list[tuple[float, list[dict]]]) -> list[dict]:
    """Match each spoken line to the subtitle line with the most words in common."""
    indexed = [(c["start"], tokens(c["text"])) for c in cues]
    windows = []
    for start, segments in segments_by_window:
        heard, diffs = 0, []
        for seg in segments:
            said = tokens(seg.get("text", ""))
            if len(said) < MIN_MATCH_TOKENS:
                continue
            heard += 1
            at = start + float(seg.get("start", 0))
            best, best_score = None, 0.0
            for cue_start, cue_tokens in indexed:
                if abs(cue_start - at) > SEARCH_SECONDS or not cue_tokens:
                    continue
                score = len(said & cue_tokens) / len(said)
                if score > best_score:
                    best, best_score = cue_start, score
            if best is not None and best_score >= MATCH_OVERLAP:
                diffs.append(best - at)
        windows.append({"t": start + WINDOW_SECONDS / 2, "speech": heard, "diffs": diffs})
    return windows


def timeline_windows(cues: list[dict], reference: list[dict], duration: float) -> list[dict]:
    """For a subtitle with no audio in its language: per third of the video,
    the shift that lines its cue starts up with a verified subtitle's."""
    ref = sorted(c["start"] for c in reference)
    windows = []
    for third in range(3):
        lo, hi = duration * third / 3, duration * (third + 1) / 3
        part = [c["start"] for c in cues if lo <= c["start"] < hi]
        if len(part) < 8:
            windows.append({"t": (lo + hi) / 2, "speech": len(part), "diffs": []})
            continue
        best, best_hits = 0.0, 0
        for step in range(-1200, 1201, 2):  # -120 s .. +120 s in 0.2 s steps
            shift = step / 10
            hits = sum(1 for s in part if _near(ref, s - shift, 0.4))
            # On a tie the smaller shift wins: evenly spaced lines repeat.
            if hits > best_hits or (hits == best_hits and abs(shift) < abs(best)):
                best, best_hits = shift, hits
        # The search steps are coarse next to the tolerance: settle on the
        # median distance of the lines that matched.
        exact = [s - nearest for s in part if (nearest := _nearest(ref, s - best)) is not None and abs(s - best - nearest) <= 0.4]
        best = statistics.median(exact) if exact else best
        diffs = [best] * best_hits if best_hits >= len(part) * 0.35 else []
        windows.append({"t": (lo + hi) / 2, "speech": len(part), "diffs": diffs})
    return windows


def _nearest(sorted_values: list[float], value: float) -> float | None:
    import bisect
    i = bisect.bisect_left(sorted_values, value)
    near = [sorted_values[j] for j in (i - 1, i) if 0 <= j < len(sorted_values)]
    return min(near, key=lambda x: abs(x - value)) if near else None


def _near(sorted_values: list[float], value: float, tolerance: float) -> bool:
    import bisect
    i = bisect.bisect_left(sorted_values, value - tolerance)
    return i < len(sorted_values) and sorted_values[i] <= value + tolerance


# --- media -------------------------------------------------------------------

def probe(video: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=index,codec_type:stream_tags=language:stream_disposition=default",
         "-of", "json", str(video)], capture_output=True, text=True, timeout=120)
    data = json.loads(out.stdout or "{}")
    audio = [{"index": s["index"], "lang": base_lang((s.get("tags") or {}).get("language")),
              "default": bool((s.get("disposition") or {}).get("default"))}
             for s in data.get("streams", []) if s.get("codec_type") == "audio"]
    return {"duration": float((data.get("format") or {}).get("duration") or 0), "audio": audio}


def default_track(info: dict) -> dict | None:
    audio = info.get("audio") or []
    return next((s for s in audio if s["default"]), audio[0] if audio else None)


def audio_track(info: dict, lang: str) -> int | None:
    for stream in info["audio"]:
        if stream["lang"] == lang:
            return stream["index"]
    if lang == "en" and len(info["audio"]) == 1 and not info["audio"][0]["lang"]:
        return info["audio"][0]["index"]  # one untagged track: most likely the original
    return None


def transcribe_window(video: Path, track: int, start: float, lang: str) -> list[dict]:
    wav = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{start:.1f}", "-t", str(WINDOW_SECONDS),
                          "-i", str(video), "-map", f"0:{track}", "-ac", "1", "-ar", "16000", "-f", "wav", "-"],
                         capture_output=True, timeout=300).stdout
    if not wav:
        return []
    boundary = uuid.uuid4().hex
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"audio_file\"; filename=\"w.wav\"\r\n"
            "Content-Type: audio/wav\r\n\r\n").encode() + wav + f"\r\n--{boundary}--\r\n".encode()
    url = f"{WHISPER_API_URL}?task=transcribe&output=json&encode=true&language={lang}"
    request = urllib.request.Request(url, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.load(response).get("segments") or []


def subtitle_files(video: Path) -> list[tuple[Path, str, set]]:
    """(path, language, flags) of the full SRT files beside VIDEO."""
    stem, found = video.stem, []
    for sub in video.parent.glob(glob_escape(stem) + ".*srt"):
        if sub.suffix.lower() != ".srt":
            continue
        parts = [p.lower() for p in sub.name[len(stem):].split(".")[1:-1]]
        if not parts or "ai" in parts or "forced" in parts or not sub.name.startswith(stem + "."):
            continue
        lang = next((base_lang(p) for p in parts if p not in FLAG_TOKENS), "")
        if lang and re.fullmatch(r"[a-z]{2,3}", lang):
            found.append((sub, lang, set(parts) & FLAG_TOKENS))
    return found


def glob_escape(text: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", text)


def videos(roots: list[Path]):
    for root in roots:
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if name.lower().endswith(VIDEO_EXTS):
                    yield Path(dirpath) / name


# --- state, actions ----------------------------------------------------------

def load_state() -> dict:
    try:
        state = json.loads(STATE_FILE.read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=STATE_FILE.parent, prefix=".subtitle_sync.")
    with os.fdopen(fd, "w") as stream:
        json.dump(state, stream)
    os.chmod(temporary, 0o644)
    os.replace(temporary, STATE_FILE)


def signature(path: Path) -> str:
    st = path.stat()
    return f"{st.st_size}:{int(st.st_mtime)}"


def quarantine_copy(path: Path, kind: str, move: bool) -> Path:
    target = QUARANTINE / kind / time.strftime("%Y%m%d") / path.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        target = target.with_name(f"{target.stem}.{int(time.time())}{target.suffix}")
    (shutil.move if move else shutil.copy2)(str(path), str(target))
    with (QUARANTINE / "quarantine.log").open("a") as handle:
        handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\tsubtitle-sync-{kind}\t{path}\t{target}\n")
    return target


def plexmind_translations(video: Path, besides: Path) -> list[Path]:
    out = []
    for sub, _lang, _flags in subtitle_files(video):
        if sub != besides:
            try:
                if is_plexmind(sub.read_text(encoding="utf-8", errors="replace")):
                    out.append(sub)
            except OSError:
                pass
    return out


def cheap_flags(cues: list[dict], info: dict | None) -> list[str]:
    """Signs of a mismatch that cost no GPU time."""
    flags = []
    if not cues:
        return ["empty"]
    if info and info["duration"]:
        dur = info["duration"]
        if cues[-1]["end"] > dur + 5:
            flags.append("runs past the end of the video")
        span = cues[-1]["end"] - cues[0]["start"]
        if span < dur * 0.5:
            flags.append("covers under half the video")
        audio = info["audio"]
        default = next((s for s in audio if s["default"]), audio[0] if audio else None)
        if default and default["lang"] not in ("en", "") and any(s["lang"] == "en" for s in audio):
            flags.append(f"default audio is {default['lang']}, not English")
    return flags


def check_one(video: Path, sub: Path, lang: str, cues: list[dict], info: dict, verified: dict) -> dict:
    track = audio_track(info, lang)
    if track is not None:
        segments = []
        for position in WINDOW_POSITIONS:
            start = max(0.0, min(info["duration"] * position, info["duration"] - WINDOW_SECONDS - 5))
            segments.append((start, transcribe_window(video, track, start, lang)))
        result = verdict(speech_windows(cues, segments))
        if result["verdict"] == "inconclusive" and result.get("speech_lines", 0) >= MIN_SPEECH_LINES:
            # Lines were heard but too few windows agreed: listen to two more.
            for position in EXTRA_POSITIONS:
                start = max(0.0, min(info["duration"] * position, info["duration"] - WINDOW_SECONDS - 5))
                segments.append((start, transcribe_window(video, track, start, lang)))
            segments.sort(key=lambda s: s[0])
            result = verdict(speech_windows(cues, segments))
        result["method"] = f"speech (audio track {track})"
        result["track"] = track
        return result
    reference = verified.get(str(video))
    if reference:
        result = verdict(timeline_windows(cues, reference, info["duration"]))
        result["method"] = "cue timing against a verified subtitle"
        return result
    return {"verdict": "inconclusive", "why": f"no {lang} audio and no verified subtitle to compare with",
            "method": "none"}


# What act() answers for a subtitle it would have changed while a translation
# was working on the video. scan() then checks that subtitle again next run.
BUSY = "reported (its video is being translated right now; checked again on the next run)"


def act(result: dict, video: Path, sub: Path, lang: str, cues: list[dict], info: dict,
        fix: bool, targets: set, retranscribe: list) -> str:
    v = result["verdict"]
    if v in ("ok", "inconclusive"):
        return "none"
    if v in ("slightly_off", "partly_off"):
        return "reported"
    if not fix:
        return "reported"
    track = result.get("track")
    default = default_track(info)
    if track is not None and default is not None and track != default["index"] \
            and default["lang"] not in ("", lang):
        # The subtitle may be timed for the audio Plex plays by default (an
        # English subtitle for Japanese audio); judged against the dub, it
        # only looks wrong. Leave it to a person.
        return f"reported (the default audio is {default['lang']}; this subtitle may be timed for it)"
    languages = {s["lang"] for s in info["audio"] if s["lang"]}
    if v == "different_cut" and "does not match" in result.get("why", "") and len(languages) > 1:
        return "reported (the video has audio in several languages)"
    # Everything below rewrites or moves subtitles of this video, the
    # translations PlexMind made among them. A translation that runs beside
    # this job may be reading or replacing those very files.
    with video_claims.claim(video.with_suffix("")) as mine:
        if not mine:
            return BUSY
        if v in ("shifted", "stretched"):
            a, b = result["a"], result["b"]
            for path in [sub] + plexmind_translations(video, sub):
                try:
                    own = parse_srt(path.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    continue
                quarantine_copy(path, "sync-backups", move=False)
                write_srt(path, transform(own, a, b))
            return "retimed"
        # different_cut: only a subtitle PlexMind can make again is replaced.
        if lang == "en" and audio_track(info, "en") is not None:
            for path in [sub] + plexmind_translations(video, sub):
                quarantine_copy(path, "sync-replaced", move=True)
            retranscribe.append(str(video))
            return "replaced"
        if lang in targets:
            quarantine_copy(sub, "sync-replaced", move=True)
            return "removed; translation will redo it"
    return "reported (PlexMind cannot make this language)"


def scan(retranscribe_file: str | None, deadline: float | None) -> int:
    current = mode()
    if current == "off":
        log("Subtitle sync check is off.")
        return 0
    fix = current == "fix"
    roots = [Path(p) for p in (os.getenv("MOVIE_DIR", "/media/movies"), os.getenv("TV_DIR", "/media/tv")) if p]
    targets = {base_lang(t) for t in os.getenv("TARGET_LANGUAGES", "zh,es-MX").split(",") if t.strip()}
    budget = int(os.getenv("SUBTITLE_SYNC_MAX_PER_RUN", "200"))
    probe_until = time.time() + 60 * float(os.getenv("SUBTITLE_SYNC_PROBE_MINUTES", "10"))
    state = load_state()
    subs_state = state.setdefault("subtitles", {})
    video_state = state.setdefault("videos", {})
    now = time.time()

    # 1. Candidates: subtitles PlexMind did not write, new or changed since checked.
    candidates = []
    for video in videos(roots):
        for sub, lang, _flags in subtitle_files(video):
            key = str(sub)
            try:
                sig = signature(sub)
            except OSError:
                continue
            known = subs_state.get(key)
            if known and known.get("sig") == sig and not (
                    known.get("verdict") == "inconclusive" and now - known.get("checked", 0) > RECHECK_DAYS * 86400):
                continue
            candidates.append((video, sub, lang, sig))
    log(f"{len(candidates)} subtitle(s) to check.")

    # 2. Free checks, while time allows: flagged files go first.
    ranked, infos = [], {}
    for video, sub, lang, sig in candidates:
        try:
            text = sub.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if is_plexmind(text):
            subs_state[str(sub)] = {"sig": sig, "checked": now, "verdict": "plexmind", "lang": lang, "video": str(video)}
            continue
        cues = parse_srt(text)
        info = None
        if time.time() < probe_until:
            vkey, vsig = str(video), signature(video)
            cached = video_state.get(vkey)
            if cached and cached.get("sig") == vsig:
                info = cached["info"]
            else:
                try:
                    info = probe(video)
                    video_state[vkey] = {"sig": vsig, "info": info}
                except (OSError, ValueError, subprocess.SubprocessError):
                    info = None
            infos[vkey] = info
        flags = cheap_flags(cues, info)
        ranked.append((0 if flags else (1 if info else 2), video, sub, lang, sig, cues, flags))
    ranked.sort(key=lambda r: (r[0], -r[2].stat().st_mtime if r[2].exists() else 0))
    save_state(state)

    # 3. Speech checks, English first (other languages compare against it).
    ranked.sort(key=lambda r: (r[0], r[3] != "en"))
    verified = {}
    for key, entry in subs_state.items():
        if entry.get("verdict") in ("ok", "plexmind") and entry.get("lang") == "en" and Path(key).exists():
            try:
                verified.setdefault(entry["video"], parse_srt(Path(key).read_text(encoding="utf-8", errors="replace")))
            except (OSError, KeyError):
                pass
    retranscribe: list[str] = []
    changed_videos: set[str] = set()
    checked = 0
    for _rank, video, sub, lang, sig, cues, flags in ranked:
        if checked >= budget or (deadline and time.time() > deadline - 120):
            log(f"Stopping: {'checked ' + str(budget) + ' this run' if checked >= budget else 'out of time'}; "
                f"{len(ranked) - checked} left for next time.")
            break
        if not sub.exists() or not cues:
            continue
        info = infos.get(str(video))
        try:
            if info is None:
                info = probe(video)
                video_state[str(video)] = {"sig": signature(video), "info": info}
            result = check_one(video, sub, lang, cues, info, verified)
            action = act(result, video, sub, lang, cues, info, fix, targets, retranscribe)
        except Exception as exc:  # one bad file must not stop the run
            log(f"ERROR {sub.name}: {type(exc).__name__}: {exc}")
            continue
        checked += 1
        if result["verdict"] == "ok" and lang == "en":
            verified[str(video)] = cues
        if action in ("replaced", "removed; translation will redo it", "retimed"):
            changed_videos.add(str(video))
        subs_state[str(sub)] = {
            # A retimed file keeps its old signature, so the next run checks the fix.
            # One left alone for a translation has none: the next run checks it again.
            "sig": None if action == BUSY else sig if action == "retimed" or not sub.exists() else signature(sub),
            "checked": time.time(), "lang": lang,
            "video": str(video), "flags": flags, "action": action,
            **{k: result[k] for k in ("verdict", "why", "offsets", "method", "matched_lines", "speech_lines") if k in result},
        }
        audio_note = next((f for f in flags if f.startswith("default audio")), None)
        if audio_note:
            state.setdefault("audio_defaults", {})[str(video)] = audio_note
        if result["verdict"] != "ok":
            log(f"{result['verdict'].upper()} {sub.name}: {result.get('why', '')} -> {action}")
        if checked % 10 == 0:
            save_state(state)
    state["last_run"] = {"at": time.time(), "checked": checked, "left": max(0, len(ranked) - checked),
                         "mode": current, "replaced": len(retranscribe)}
    save_state(state)
    if changed_videos:
        refresh_plex(changed_videos)
    if retranscribe_file:
        # Appended: videos left from a run that stopped before transcribing them stay listed.
        with Path(retranscribe_file).open("a", encoding="utf-8") as handle:
            handle.write("".join(v + "\n" for v in retranscribe))
    log(f"Checked {checked} subtitle(s); {len(retranscribe)} video(s) need a new transcript.")
    return 0


def refresh_plex(changed: set[str]) -> None:
    """Make Plex and PlexMind's subtitle cache forget files that moved, so
    transcription and translation do not skip those videos as covered."""
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import subtitle_inventory as inv
    except ImportError:
        return
    try:
        cache = inv._load(inv.CACHE_FILE)
        for video in changed:
            cache.pop(video, None)
        inv._save(inv.CACHE_FILE, cache)
    except Exception:
        pass
    if not (inv.PLEX_URL and inv.PLEX_TOKEN):
        return
    try:
        index = inv.plex_index()
    except Exception:
        return
    for video in changed:
        key = index.get(video)
        if not key:
            continue
        request = urllib.request.Request(f"{inv.PLEX_URL}/library/metadata/{key}/refresh", method="PUT",
                                         headers={"X-Plex-Token": inv.PLEX_TOKEN})
        try:
            urllib.request.urlopen(request, timeout=20).close()
        except Exception:
            pass


def summary() -> dict:
    state = load_state()
    counts, recent = {}, []
    for path, entry in (state.get("subtitles") or {}).items():
        counts[entry.get("verdict", "?")] = counts.get(entry.get("verdict", "?"), 0) + 1
        if entry.get("verdict") not in ("ok", "plexmind", None):
            recent.append({"file": path, **{k: entry.get(k) for k in ("verdict", "why", "action", "checked", "offsets", "lang")}})
    recent.sort(key=lambda r: r.get("checked") or 0, reverse=True)
    return {"mode": mode(), "counts": counts, "last_run": state.get("last_run"),
            "problems": recent[:200], "audio_defaults": sorted((state.get("audio_defaults") or {}).items())[:200]}


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "summary":
        print(json.dumps(summary()))
        return 0
    if len(argv) >= 2 and argv[1] == "scan":
        args = dict(zip(argv[2::2], argv[3::2]))
        deadline = float(args["--deadline"]) if args.get("--deadline") else None
        return scan(args.get("--retranscribe-file"), deadline)
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
