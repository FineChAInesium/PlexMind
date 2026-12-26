#!/usr/bin/env python3
"""
A subtitle people made comes before PlexMind's own transcript.

PlexMind does not transcribe a video that has a subtitle in the transcription
language inside it. A transcript can still sit beside such a video: it was
made before that check existed, or the video file was replaced since by one
that carries subtitles. The video then has two English subtitles, Plex lists
both, and translations are made from the machine's.

For every transcript of PlexMind's own whose video holds a full text subtitle
in the same language, this moves the transcript to
DATA_DIR/quarantine/human-first. Nothing is deleted. The rest needs no code
here: Plex shows the subtitle inside the video, transcription leaves the video
alone, and translation reads the subtitle inside it.

- "PlexMind's own" takes two things. The file carries the watermark, and it
  reads like a speech model wrote it. The watermark job stamps every subtitle
  in the library, so a subtitle people made can carry the watermark too; what
  tells the two apart is what subtitlers add and speech models do not:
  italics, a dash for a second speaker, sounds in brackets, music notes,
  speaker names, three-line cues, lines in capitals. A file with any of these
  on 1% of its lines or more is taken for people's work and left alone.
- "Full" is judged against the transcript: at least MIN_SOURCE_CUES lines and
  HUMAN_FIRST_MIN_SHARE (0.4) of the transcript's, so a track of signs, or of
  the foreign lines only, does not stand in for a whole transcript. Forced and
  commentary tracks never count, and a picture subtitle (PGS) is no text.
  Most files say how many lines a track has. Where one does not, the lines
  are counted in the five minutes in which the transcript has the most, and
  compared with the transcript's there: that reads five minutes of the video,
  where pulling the track out would read all of it.
- Only a track inside the file counts. A subtitle Plex lists for the video
  may be the very transcript beside it.
- Translations made from the transcript stay where they are. Those that
  follow it cue for cue, and that neither the agent nor a cloud model made,
  are noted in the redo record (translation_redo.py): a redo then makes them
  again from the subtitle people made.
- A transcript put back with "restore" is left alone from then on.

Usage: human_first.py list [--seconds N] SCAN_DIR...
           What would move. Changes nothing in the library.
       human_first.py apply [--seconds N] SCAN_DIR...
           Move them. One line per transcript, a summary, and TOTAL:<moved>.
       human_first.py restore [TRANSCRIPT...]
           Put transcripts back where they were (all of them, without names).

--seconds (default 600) caps the time spent counting lines inside videos.
That is only needed where the file does not say how many lines a track has;
what is left over waits for the next run.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import subtitle_inventory as inventory  # noqa: E402
import translation_redo as redo  # noqa: E402
import video_claims  # noqa: E402

VIDEO_EXTENSIONS = (".mkv", ".mp4", ".avi", ".mov", ".wmv", ".m4v")
LEGACY_WATERMARK = re.compile(r"fine\s*chainesium", re.I)
LANGUAGE_TAG = re.compile(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})?")
_CUE = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->")
# A track that is signs or songs by its own title is not the dialogue.
PARTIAL_TITLE = re.compile(r"\b(signs?|songs?|karaoke|lyrics)\b", re.I)
WINDOW = 300             # seconds of the video looked at where the file gives no count
MIN_WINDOW_LINES = 30    # a transcript with fewer in its busiest WINDOW cannot be compared that way
DEFAULT_SECONDS = 600.0
NOTE = "its source gave way to the subtitle inside the video"

_TAG = re.compile(r"<[^>]+>|\{\\[^}]*\}")
_SOUND = re.compile(r"\[[^\]]*\]|\([^)]*\)")
_SPEAKER = re.compile(r"^(?:-\s*)?(?:[A-Z][A-Z0-9 .'\-#]{1,24}):\s+")
MAX_MARKUP = 0.01        # a file with this share of subtitlers' markup, or more, is people's work
# Raised when what counts as people's work changes: a verdict remembered from
# before is then looked at again. 2: letters without capitals (Chinese, Arabic)
# no longer count as lines in capitals.
RULES = 2

MOVE, KEEP, WAIT = "move", "keep", "wait"
# Why a transcript stays, as counted in the summary.
NOT_OURS = "not PlexMind's own"
PEOPLE = "with the watermark, but written by people"
NO_TRACK = "no text subtitle of that language inside the video"
TOO_SHORT = "the subtitle inside the video is not a full one"
THIN = "the transcript has too few lines to compare"
PUT_BACK = "put back by hand"
UNREADABLE = "could not be read"
BUSY = "being translated right now (looked at again on the next run)"


def data_dir() -> Path:
    return Path(os.getenv("DATA_DIR", "/app/data"))


def away_dir() -> Path:
    return Path(os.getenv("HUMAN_FIRST_DIR", str(data_dir() / "quarantine" / "human-first")))


def state_path() -> Path:
    return data_dir() / "human_first.json"


def language() -> str:
    return inventory.base_lang(os.getenv("HUMAN_FIRST_LANGUAGE") or os.getenv("TRANSCRIPTION_LANGUAGE") or "en") or "en"


def min_share() -> float:
    try:
        return max(0.0, min(1.0, float(os.getenv("HUMAN_FIRST_MIN_SHARE", "0.4"))))
    except ValueError:
        return 0.4


def read_text(path) -> str:
    with open(path, "rb") as handle:
        raw = handle.read(20_000_000)
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    return raw.decode("utf-8-sig", "replace")


def is_plexmind(text: str) -> bool:
    """True for a subtitle that carries PlexMind's watermark, the old one included."""
    search = (os.getenv("WATERMARK_SEARCH") or "PlexMind").strip().casefold()
    return (bool(search) and search in text.casefold()) or bool(LEGACY_WATERMARK.search(text))


def markup_share(text: str) -> float:
    """How much of a subtitle carries what subtitlers add and speech models do
    not, per line of dialogue: italics, a dash for a second speaker, sounds in
    brackets, music notes, speaker names, cues of three lines, capitals. The
    watermark's own line is not counted. Capitals are counted only where the
    letters have them: a line of Chinese is the same in upper and lower case."""
    cues = marks = 0
    for block in re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = block.strip().split("\n")
        at = next((index for index, line in enumerate(lines) if _CUE.search(line)), None)
        if at is None:
            continue
        raw = [line for line in lines[at + 1:] if line.strip()]
        plain = [_TAG.sub("", line).strip() for line in raw]
        body = " ".join(plain).strip()
        if not body or is_plexmind(body):
            continue
        cues += 1
        marks += any("<i>" in line or "{\\i1}" in line for line in raw)
        marks += any(line.startswith(("-", "\u2013")) for line in plain)
        marks += bool(_SOUND.search(body))
        marks += any(note in body for note in "\u266a\u266b")
        marks += any(_SPEAKER.match(line) for line in plain)
        marks += len(raw) >= 3
        marks += len(body) > 8 and body.upper() == body and body.lower() != body
    return marks / cues if cues else 0.0


def signature(path) -> str:
    status = os.stat(path)
    return f"{status.st_size}:{int(status.st_mtime)}"


def load_state() -> dict:
    try:
        state = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    for key, kind in (("seen", dict), ("counted", dict), ("keep", list)):
        if not isinstance(state.get(key), kind):
            state[key] = kind()
    return state


def save_state(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        json.dump(state, handle)
    os.replace(handle.name, path)


def text_tracks(video, lang: str, run=subprocess.run) -> list[dict] | None:
    """The text subtitles in LANG inside VIDEO that translation could read, the
    one it would read first: [{"position", "cues", "sdh"}]. "cues" is None
    where the file does not say how many lines the track has. None when the
    video could not be read."""
    try:
        result = run(["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries",
                      "stream=codec_name:stream_tags:stream_disposition=forced,hearing_impaired", "-of", "json", str(video)],
                     capture_output=True, text=True, timeout=120)
        streams = json.loads(result.stdout or "{}").get("streams")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if not isinstance(streams, list):
        return None
    found = []
    for position, stream in enumerate(streams):
        tags = {str(key).lower(): value for key, value in (stream.get("tags") or {}).items()}
        disposition = stream.get("disposition") or {}
        title = tags.get("title")
        if (stream.get("codec_name") in inventory.EMBEDDED_TEXT_CODECS and inventory.base_lang(tags.get("language")) == lang
                and inventory.usable_source(disposition.get("forced"), title)):
            # mkvmerge writes NUMBER_OF_FRAMES, or NUMBER_OF_FRAMES-eng.
            frames = next((str(value) for key, value in tags.items() if key.startswith("number_of_frames")), "")
            found.append({"position": position, "cues": int(frames) if frames.isdigit() else None,
                          "sdh": inventory.is_sdh(disposition.get("hearing_impaired"), title), "title": str(title or "")})
    found.sort(key=lambda track: track["sdh"])   # a plain track before SDH, as translation picks
    return found


def cue_starts(text: str) -> list[float]:
    """When each line of a subtitle starts, in seconds, in order."""
    return sorted(int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")[:3]) / 1000
                  for h, m, s, ms in _CUE.findall(text))


def busiest_window(starts: list[float], length: float = WINDOW) -> tuple[int, int]:
    """The LENGTH seconds in which most lines start: (its first second, the lines in it)."""
    at, most, end = 0, 0, 0
    for first, start in enumerate(starts):
        while end < len(starts) and starts[end] < start + length:
            end += 1
        if end - first > most:
            at, most = int(start), end - first
    return at, most


def count_in_window(video, position: int, at: int, run=subprocess.run) -> int | None:
    """Lines of VIDEO's subtitle track at POSITION that start in the WINDOW
    seconds from AT. ffprobe goes to that moment and reads only that stretch."""
    try:
        result = run(["ffprobe", "-v", "error", "-select_streams", f"s:{position}", "-read_intervals", f"{at}%+{WINDOW}",
                      "-count_packets", "-show_entries", "stream=nb_read_packets", "-of", "json", str(video)],
                     capture_output=True, text=True, timeout=300)
        return int(json.loads(result.stdout or "{}")["streams"][0]["nb_read_packets"])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError, TypeError):
        return None


class Budget:
    """The seconds a run may spend counting lines inside videos."""

    def __init__(self, seconds: float, clock=time.monotonic):
        self.left, self._clock = float(seconds), clock

    def spent(self) -> bool:
        return self.left <= 0

    def charge(self, began: float) -> None:
        self.left -= max(0.0, self._clock() - began)

    def now(self) -> float:
        return self._clock()


def judge(transcript: Path, video: Path, state: dict, lang: str, budget: Budget, run=subprocess.run) -> tuple[str, str, str]:
    """(MOVE | KEEP | WAIT, the reason as counted, the reason in full)."""
    key = str(transcript)
    if key in state["keep"]:
        return KEEP, PUT_BACK, PUT_BACK
    try:
        sigs = [signature(transcript), signature(video)]
    except OSError:
        return KEEP, UNREADABLE, UNREADABLE
    seen = state["seen"].get(key)
    if isinstance(seen, dict) and seen.get("sigs") == sigs and seen.get("lang") == lang and seen.get("share") == min_share() \
            and seen.get("rules") == RULES:
        return KEEP, seen.get("why", NOT_OURS), seen.get("detail", "")

    def keep(why: str, detail: str = "") -> tuple[str, str, str]:
        # Remembered until the transcript or the video changes: a later run
        # then looks at neither.
        state["seen"][key] = {"sigs": sigs, "lang": lang, "share": min_share(), "rules": RULES, "why": why, "detail": detail or why}
        return KEEP, why, detail or why

    try:
        text = read_text(transcript)
    except OSError:
        return KEEP, UNREADABLE, UNREADABLE
    if not is_plexmind(text):
        return keep(NOT_OURS)
    markup = markup_share(text)
    if markup >= MAX_MARKUP:
        return keep(PEOPLE, f"it carries the watermark, but {markup:.0%} of its lines have italics, speaker dashes, sounds or names: people's work")
    tracks = text_tracks(video, lang, run)
    if tracks is None:
        return KEEP, UNREADABLE, "the video could not be read"
    if not tracks:
        return keep(NO_TRACK)
    best = tracks[0]                 # the one translation would read
    if PARTIAL_TITLE.search(best["title"]):
        return keep(TOO_SHORT, "the subtitle inside the video is signs or songs only, by its title")
    starts = cue_starts(text)
    if best["cues"] is not None:
        theirs, ours, where = best["cues"], len(starts), ""
    else:
        # The file does not say how long the track is: compare the five minutes
        # in which the transcript has the most lines.
        at, ours = busiest_window(starts)
        if ours < MIN_WINDOW_LINES:
            return keep(THIN, f"the transcript has {ours} lines in its busiest five minutes: too few to compare")
        where = " in the transcript's busiest five minutes"
        counted = state["counted"].get(str(video))
        if isinstance(counted, dict) and [counted.get("sig"), counted.get("position"), counted.get("at")] == [sigs[1], best["position"], at]:
            theirs = counted.get("cues")
        elif budget.spent():
            return WAIT, WAIT, "the lines of the subtitle inside the video are not counted yet"
        else:
            began = budget.now()
            theirs = count_in_window(video, best["position"], at, run)
            budget.charge(began)
            if theirs is not None:
                state["counted"][str(video)] = {"sig": sigs[1], "position": best["position"], "at": at, "cues": theirs}
        if not isinstance(theirs, int):
            return KEEP, UNREADABLE, "the subtitle inside the video could not be read"
    needed = max(inventory.MIN_SOURCE_CUES, math.ceil(min_share() * ours))
    if theirs < needed:
        return keep(TOO_SHORT, f"the subtitle inside the video has {theirs} lines{where}, the transcript {ours}: not a full one")
    return MOVE, MOVE, f"the video has its own {lang} subtitle: {theirs} lines{where}, the transcript {ours}"


def note_translations(transcript: Path, base: str, lang: str) -> int:
    """Note the translations made from TRANSCRIPT by the local model, so a
    redo makes them again from the subtitle people made. Returns how many."""
    noted = 0
    try:
        siblings = sorted(transcript.parent.iterdir())
    except OSError:
        return 0
    for sibling in siblings:
        name = sibling.name
        if sibling == transcript or not name.lower().endswith(".srt") or not name.startswith(base + "."):
            continue
        tag = name[len(base) + 1:-4]
        if not LANGUAGE_TAG.fullmatch(tag) or inventory.base_lang(tag) == lang:
            continue
        try:
            if redo.settled(str(sibling)) or redo.known_local(str(sibling)):
                continue
            if redo.follows(str(transcript), str(sibling)):
                redo.record(str(sibling), "local", note=NOTE)
                noted += 1
        except (OSError, ValueError):
            continue
    return noted


def move_away(transcript: Path, root: Path) -> Path:
    try:
        relative = Path(root.resolve().name) / transcript.resolve().relative_to(root.resolve())
    except ValueError:
        relative = Path(transcript.name)
    target = away_dir() / relative
    if target.exists():
        target = target.with_name(f"{target.name}.{int(time.time())}")
    target.parent.mkdir(parents=True, exist_ok=True)
    # The list that restore reads is opened first: a transcript is never moved
    # without its line there.
    with open(away_dir() / "moved.log", "a", encoding="utf-8", newline="\n") as handle:
        shutil.move(str(transcript), str(target))
        handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{transcript}\t{target}\n")
    return target


def transcripts(root: Path, lang: str):
    """(transcript, its video, the name they share) under ROOT."""
    suffix = f".{lang}.srt"
    for folder, _dirs, files in os.walk(root):
        videos = {os.path.splitext(name)[0]: name for name in files if os.path.splitext(name)[1].lower() in VIDEO_EXTENSIONS}
        if not videos:
            continue
        for name in sorted(files):
            if name.lower().endswith(suffix) and name[:-len(suffix)] in videos:
                base = name[:-len(suffix)]
                yield Path(folder) / name, Path(folder) / videos[base], base


def sweep(roots, apply: bool, seconds: float = DEFAULT_SECONDS, run=subprocess.run, out=print) -> tuple[int, int]:
    """Returns (moved or would move, failed)."""
    lang, state, budget = language(), load_state(), Budget(seconds)
    moved = failed = 0
    kept: dict[str, int] = {}
    try:
        for root in (Path(item) for item in roots):
            for transcript, video, base in transcripts(root, lang):
                verdict, why, detail = judge(transcript, video, state, lang, budget, run)
                if verdict != MOVE:
                    kept[why] = kept.get(why, 0) + 1
                    continue
                if not apply:
                    moved += 1
                    out(f"HUMAN FIRST: would move {transcript} ({detail})")
                    continue
                # A translation that runs beside this job reads its source a
                # second time when it is done; one moved away meanwhile would
                # make it throw its work away. The video waits for the next run.
                with video_claims.claim(transcript.parent / base) as mine:
                    if not mine:
                        kept[BUSY] = kept.get(BUSY, 0) + 1
                        continue
                    try:
                        noted = note_translations(transcript, base, lang)
                        target = move_away(transcript, root)
                    except OSError as exc:
                        failed += 1
                        out(f"HUMAN FIRST: could not move {transcript}: {type(exc).__name__}: {exc}")
                        continue
                moved += 1
                extra = f"; {noted} translation(s) made from it noted for the redo" if noted else ""
                out(f"HUMAN FIRST: {transcript} -> {target} ({detail}{extra})")
    finally:
        save_state(state)
    stays = "; ".join(f"{count} {why}" for why, count in sorted(kept.items()) if why != WAIT)
    waits = f" {kept[WAIT]} wait for the next run: their video does not say how many lines its subtitle has, and counting takes time." if kept.get(WAIT) else ""
    out(f"HUMAN FIRST: {moved} transcript(s) {'moved away' if apply else 'would move'}: the video has a subtitle of its own."
        f"{' Left as they are: ' + stays + '.' if stays else ''}{waits}")
    return moved, failed


def restore(wanted: list[str], out=print) -> int:
    """Put transcripts back. Returns how many could not be put back."""
    latest: dict[str, str] = {}
    try:
        with open(away_dir() / "moved.log", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                parts = line.rstrip("\n").split("\t")
                if len(parts) == 3:
                    latest[parts[1]] = parts[2]
    except OSError:
        out("HUMAN FIRST: nothing was moved away.")
        return 0
    state, problems, back = load_state(), 0, 0
    for original in (wanted or sorted(latest)):
        target = latest.get(original)
        if not target or not os.path.isfile(target):
            if wanted:
                out(f"HUMAN FIRST: {original} is not among the transcripts moved away.")
                problems += 1
            continue
        if os.path.exists(original):
            out(f"HUMAN FIRST: {original} has a file in its place; left in {target}.")
            problems += 1
            continue
        try:
            os.makedirs(os.path.dirname(original), exist_ok=True)
            shutil.move(target, original)
        except OSError as exc:
            out(f"HUMAN FIRST: could not put {original} back: {type(exc).__name__}: {exc}")
            problems += 1
            continue
        if original not in state["keep"]:
            state["keep"].append(original)
        back += 1
        out(f"HUMAN FIRST: put back {original}")
    save_state(state)
    out(f"HUMAN FIRST: {back} transcript(s) put back; they are left alone from now on.")
    return problems


def main(argv: list[str]) -> int:
    command, rest = (argv[1] if len(argv) > 1 else ""), argv[2:]
    if command == "restore":
        return 1 if restore(rest) else 0
    seconds = DEFAULT_SECONDS
    if len(rest) >= 2 and rest[0] == "--seconds":
        try:
            seconds = float(rest[1])
        except ValueError:
            command = ""
        rest = rest[2:]
    roots = [item for item in rest if os.path.isdir(item)]   # a library folder that is not there is not walked
    if command not in ("list", "apply") or not roots:
        print(__doc__, file=sys.stderr)
        return 2
    moved, failed = sweep(roots, command == "apply", seconds)
    print(f"TOTAL:{moved}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
