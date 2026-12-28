#!/usr/bin/env python3
"""
Older transcripts made again with the speech model in use now.

A transcript stays as it was made: a video with a subtitle beside it needs
nothing, so no run looks at it again. When the speech model changes for the
better (the speech router's models after Whisper), every transcript made
before that keeps the old model's mistakes and its timing.

This keeps a queue of such transcripts. "queue BEFORE" puts on it each
transcript of PlexMind's own that was last written before BEFORE. Every
transcription run then makes some of them again (transcribe.sh, up to
TRANSCRIPT_REDO_PER_RUN), after the videos that have no subtitle at all and
while the run has time left.

- "PlexMind's own" is judged as in human_first.py: the file carries the
  watermark and reads like a speech model wrote it. A subtitle people made is
  never queued, and one that took a queued transcript's place since is not
  written over.
- No record says which model made a transcript, so its age stands in: BEFORE
  is the day the better model was switched on (UTC).
- The worst come first: a transcript that is not in the letters of its
  language, one with minutes of nothing in it, lines that repeat, short lines
  held for many seconds. Then the oldest.
- Nothing is lost. The old transcript is copied to
  DATA_DIR/quarantine/transcript-redo before its video is transcribed, and it
  stays in the library until the new one is whole. So are the video's
  subtitles in other languages, for the length of the try: when the audio
  turns out to be in another language, the new transcript comes out under
  that language's name. One of PlexMind's own that sat there is replaced and
  its copy kept; one that people made goes back in its place. A video whose new
  transcript does not come out keeps the old one, is tried once more on a
  later run, and is then left as it is. A new transcript with less than half
  the old one's text is not taken: the old one goes back, and the new one is
  kept beside the copies.
- Translations made from the old transcript stay where they are. Those the
  local model made are noted in the redo record (translation_redo.py), so the
  agent's redo makes them again from the new transcript. With
  TRANSCRIPT_REDO_TRANSLATIONS=all, those the agent or a cloud model made are
  noted too. While a transcript waits on the queue, translation leaves it
  alone (translate.sh): a translation made today would be of the old text.
- "restore" puts the old transcripts back; they are left alone from then on.

Usage: transcript_redo.py list BEFORE SCAN_DIR...
           What would be queued, the worst first. Changes nothing.
       transcript_redo.py queue BEFORE SCAN_DIR...
           Queue them. One line per transcript, a summary, and TOTAL:<queued>.
       transcript_redo.py status
           How many wait, were made again, or were left, and why.
       transcript_redo.py stop
           Take the waiting ones off the queue. They stay as they are.
       transcript_redo.py restore [TRANSCRIPT...]
           Put the old transcripts back (all of them, without names).

       For transcribe.sh and translate.sh:
       transcript_redo.py next N        the next N videos, NUL-separated
       transcript_redo.py begin VIDEO   copy the old transcript aside
       transcript_redo.py settle VIDEO  look at what came out; exit 0 when made again
       transcript_redo.py waiting [FILE]  exit 0 when FILE waits on the queue;
                                        without FILE, the waiting transcripts, NUL-separated

BEFORE is a day (2026-12-25) or a day and a time (2026-12-25T17:41), in UTC.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import human_first as hf  # noqa: E402
import subtitle_inventory as inventory  # noqa: E402
import translation_redo as redo  # noqa: E402
import foreign_transcript  # noqa: E402

PREFIX = "TRANSCRIPT REDO:"
WAITING, DONE, LEFT, BACK = "waiting", "done", "left", "put back"
AGAIN = "again"          # not made this time; tried once more
MAX_TRIES = 2
NOTE = "its source was transcribed again"
QUEUED = "already on the queue"
SINCE = "written since"
# Its speech is in another language and PlexMind has written that down: the
# subtitle here is a translation of that transcript, or is about to give way to one.
HEARD = "of a video whose speech is transcribed in its own language"
HOLD = "in-progress"     # under the copies: the other subtitles of a video, for the length of a try

GAP = 420                # seconds without a line that count as a hole
HELD = 8.0               # a line of FEW_WORDS or fewer shown longer than this was stretched
FEW_WORDS = 3
RUN = 3                  # the same line this many times in a row is the model repeating itself
OTHER_LETTERS = 0.2      # share of letters outside the Latin alphabet that says "another language"
ACCENTS = 0.015          # English has next to no accented letters; Spanish, French or German has more than this
MUCH_SHORTER = 0.5       # a new transcript with less of the old one's text than this is not taken
# Languages written in Latin letters: only for these does a transcript in
# other letters mean it is in the wrong language.
LATIN = frozenset("en es fr de it pt nl sv da no nb fi pl cs sk hu ro tr id ms vi tl ca hr sl et lv lt is ga cy af sw".split())

_TIMING = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})")
_TAG = re.compile(r"<[^>]+>|\{\\[^}]*\}")


def away_dir() -> Path:
    return Path(os.getenv("TRANSCRIPT_REDO_DIR", str(hf.data_dir() / "quarantine" / "transcript-redo")))


def state_path() -> Path:
    return hf.data_dir() / "transcript_redo.json"


def note_everything() -> bool:
    return (os.getenv("TRANSCRIPT_REDO_TRANSLATIONS") or "local").strip().lower() == "all"


def load_state() -> dict:
    """{"items": {video: {...}}, "keep": [transcripts put back by hand]}"""
    try:
        state = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    items = state.get("items")
    state["items"] = {video: item for video, item in (items.items() if isinstance(items, dict) else ())
                      if isinstance(item, dict) and isinstance(item.get("transcript"), str)}
    if not isinstance(state.get("keep"), list):
        state["keep"] = []
    return state


def save_state(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        json.dump(state, handle)
    os.replace(handle.name, path)


def parse_before(text: str) -> float | None:
    """The moment BEFORE names, in UTC, or None when it is not a day."""
    for pattern in ("%Y-%m-%d", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text.strip(), pattern).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def day(moment: float) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).strftime("%Y-%m-%d")


def _seconds(hours: str, minutes: str, seconds: str, millis: str) -> float:
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(millis.ljust(3, "0")[:3]) / 1000


def cues(text: str) -> list[tuple[float, float, str]]:
    """(start, end, what is said) of every line but the watermark, in order."""
    found = []
    for block in re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = block.strip().split("\n")
        for index, line in enumerate(lines[:3]):
            match = _TIMING.search(line)
            if not match:
                continue
            body = " ".join(_TAG.sub("", item).strip() for item in lines[index + 1:]).strip()
            if body and not hf.is_plexmind(body):
                parts = match.groups()
                found.append((_seconds(*parts[:4]), _seconds(*parts[4:]), body))
            break
    found.sort(key=lambda cue: cue[0])
    return found


def _said(body: str) -> str:
    return re.sub(r"\W+", " ", body).strip().casefold()


def repeated(found: list) -> set[int]:
    """Positions of the lines that say the same thing RUN times or more in a row."""
    inside: set[int] = set()
    first = 0
    for at in range(1, len(found) + 1):
        if at < len(found) and _said(found[first][2]) and _said(found[at][2]) == _said(found[first][2]):
            continue
        if at - first >= RUN:
            inside.update(range(first, at))
        first = at
    return inside


def other_script(found: list, lang: str) -> bool:
    """True when a transcript filed under LANG, a language written in Latin
    letters, is largely in other letters: it is not in LANG at all."""
    letters = [letter for _start, _end, body in found for letter in body if letter.isalpha()]
    return lang in LATIN and bool(letters) and sum(ord(letter) > 0x24F for letter in letters) >= OTHER_LETTERS * len(letters)


def other_language(found: list, lang: str) -> bool:
    """True when a transcript filed under LANG is not written the way LANG
    is: in other letters, or for English with the accents of another
    language. Says nothing for a language not written in Latin letters."""
    if other_script(found, lang):
        return True
    letters = [letter for _start, _end, body in found for letter in body if letter.isalpha()]
    return lang == "en" and bool(letters) and sum(ord(letter) > 0x7F for letter in letters) >= ACCENTS * len(letters)


def weight(found: list) -> int:
    """How much text a transcript holds: its letters and digits, without the
    lines that only repeat."""
    skip = repeated(found)
    return sum(sum(letter.isalnum() for letter in body) for at, (_start, _end, body) in enumerate(found) if at not in skip)


def defects(found: list, lang: str) -> tuple[int, list[str]]:
    """How bad a transcript looks, from its text alone, and what is wrong with it."""
    score, marks = 0, []
    if other_language(found, lang):
        score += 100_000
        marks.append("not in the letters of its language")
    widest = max((later[0] - earlier[1] for earlier, later in zip(found, found[1:])), default=0.0)
    if widest >= GAP:
        score += 20_000
        marks.append(f"{int(widest // 60)} minutes with no lines")
    again = len(repeated(found))
    if again:
        score += 10 * again
        marks.append(f"{again} lines that repeat")
    held = sum(end - start > HELD and len(body.split()) <= FEW_WORDS for start, end, body in found)
    if held:
        score += 3 * held
        marks.append(f"{held} short lines held over {HELD:.0f} seconds")
    return score, marks


def relative(transcript: Path, root: Path) -> Path:
    try:
        return Path(root.resolve().name) / transcript.resolve().relative_to(root.resolve())
    except ValueError:
        return Path(transcript.name)


def look(roots, before: float, state: dict, lang: str) -> tuple[list[dict], dict[str, int]]:
    """(the transcripts to queue, the worst first; why the others stay)."""
    by_hand = set(state["keep"]) | set(hf.load_state()["keep"])
    heard = {path[: -len(f".{tag}.srt")] for tag, path in foreign_transcript.noted()}
    found: list[dict] = []
    stays: dict[str, int] = {}

    def stay(why: str) -> None:
        stays[why] = stays.get(why, 0) + 1

    for root in (Path(item) for item in roots):
        for transcript, video, base in hf.transcripts(root, lang):
            item = state["items"].get(str(video))
            if item and item.get("state") == WAITING:
                stay(QUEUED)
                continue
            if str(transcript.parent / base) in heard:
                stay(HEARD)
                continue
            if str(transcript) in by_hand:
                stay(hf.PUT_BACK)
                continue
            try:
                written = os.stat(transcript).st_mtime
                if written >= before:
                    stay(SINCE)
                    continue
                text = hf.read_text(transcript)
            except OSError:
                stay(hf.UNREADABLE)
                continue
            if not hf.is_plexmind(text):
                stay(hf.NOT_OURS)
                continue
            if hf.markup_share(text) >= hf.MAX_MARKUP:
                stay(hf.PEOPLE)
                continue
            score, marks = defects(cues(text), lang)
            found.append({"video": str(video), "transcript": str(transcript), "kept_as": str(relative(transcript, root)),
                          "score": score, "marks": marks, "written": int(written), "before": int(before)})
    found.sort(key=lambda item: (-item["score"], item["written"], item["transcript"]))
    return found, stays


def lined_up(state: dict) -> list[tuple[str, dict]]:
    """The waiting videos in the order they are taken."""
    waiting = [(video, item) for video, item in state["items"].items() if item.get("state") == WAITING]
    return sorted(waiting, key=lambda pair: (-int(pair[1].get("score", 0)), int(pair[1].get("written", 0)), pair[0]))


def sweep(roots, before: float, apply: bool, out=print) -> int:
    """Name, or queue, the old transcripts. Returns how many."""
    lang, state = hf.language(), load_state()
    found, stays = look(roots, before, state, lang)
    for item in found:
        marks = "; ".join(item["marks"])
        out(f"{PREFIX} {'queued' if apply else 'would queue'} {item['transcript']} "
            f"(written {day(item['written'])}{': ' + marks if marks else ''})")
        if apply:
            video = item.pop("video")
            state["items"][video] = {**item, "state": WAITING, "tries": 0, "queued": int(time.time())}
    if apply and found:
        save_state(state)
    left = "; ".join(f"{count} {why}" for why, count in sorted(stays.items()))
    out(f"{PREFIX} {len(found)} transcript(s) of PlexMind's own, last written before {day(before)}, "
        f"{'are queued' if apply else 'would be queued'} to be made again, the worst first."
        f"{' Left as they are: ' + left + '.' if left else ''}")
    if apply:
        out(f"{PREFIX} {len(lined_up(state))} wait on the queue in all.")
    return len(found)


def keep(transcript: Path, kept_as: str) -> Path:
    """Copy TRANSCRIPT aside, with its times. Returns where the copy is."""
    target = away_dir() / kept_as
    if target.is_file() and hf.signature(target) == hf.signature(transcript):
        return target                      # the copy an earlier try made
    if target.exists():
        target = target.with_name(f"{target.name}.{int(time.time())}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(transcript, target)
    if target.stat().st_size != transcript.stat().st_size:
        target.unlink(missing_ok=True)
        raise OSError("the copy is not complete")
    with open(away_dir() / "kept.log", "a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{transcript}\t{target}\n")
    return target


def set_aside(path: Path, kept_as: str, folder: str) -> Path:
    """Move a transcript that is not wanted in the library into FOLDER beside the copies."""
    target = away_dir() / folder / kept_as
    if target.exists():
        target = target.with_name(f"{target.name}.{int(time.time())}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(target))
    return target


def beside(transcript: Path, base: str, lang: str) -> list[Path]:
    """The finished subtitles of the same video in a language other than LANG:
    BASE.<tag>.srt. A transcript still being written (BASE.ai-<tag>.srt) is
    not one."""
    try:
        found = sorted(transcript.parent.iterdir())
    except OSError:
        return []
    others = []
    for path in found:
        name = path.name
        if path == transcript or not name.lower().endswith(".srt") or not name.startswith(base + "."):
            continue
        tag = name[len(base) + 1:-4]
        if hf.LANGUAGE_TAG.fullmatch(tag) and tag.lower().split("-")[0] != "ai" and inventory.base_lang(tag) != lang \
                and path.is_file():
            others.append(path)
    return others


def hold(item: dict, base: str, lang: str) -> None:
    """Copy the other subtitles of the video aside for the length of a try. A
    video whose audio turns out to be in another language gets its new
    transcript under that language's name, where a subtitle may sit already."""
    folder = away_dir() / HOLD / Path(item["kept_as"]).parent
    held = {}
    for path in beside(Path(item["transcript"]), base, lang):
        text = hf.read_text(path)
        target = folder / path.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        if target.stat().st_size != path.stat().st_size:
            raise OSError("the copy is not complete")
        held[str(path)] = {"held": str(target), "stamp": hf.signature(path),
                           "ours": hf.is_plexmind(text) and hf.markup_share(text) < hf.MAX_MARKUP}
    item["beside"] = held


def release(item: dict) -> tuple[list[str], list[str]]:
    """Look at the other subtitles of the video after a try. One the run did
    not touch needs nothing. One it wrote over is dealt with by whose it was:
    PlexMind's own stays replaced, and its old copy is kept beside the old
    transcript; a subtitle that is not PlexMind's own goes back in its place,
    and what the run wrote there is kept under not-taken.
    Returns (the names replaced, the names put back)."""
    replaced, back = [], []
    kept_dir = Path(item["kept_as"]).parent
    for original, was in (item.pop("beside", None) or {}).items():
        path, held = Path(original), Path(was["held"])
        if not held.is_file():
            continue
        if path.is_file() and hf.signature(path) == was.get("stamp"):
            held.unlink()
            continue
        if was.get("ours"):
            target = away_dir() / kept_dir / path.name
            if target.exists():
                target = target.with_name(f"{target.name}.{int(time.time())}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(held), str(target))
            with open(away_dir() / "kept.log", "a", encoding="utf-8", newline="\n") as handle:
                handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{path}\t{target}\n")
            item.setdefault("replaced", []).append({"path": original, "kept": str(target)})
            replaced.append(path.name)
        else:
            if path.is_file():
                set_aside(path, str(kept_dir / path.name), "not-taken")
            shutil.move(str(held), str(path))
            back.append(path.name)
    folder = away_dir() / HOLD / kept_dir
    while folder != away_dir():
        try:
            folder.rmdir()               # only when nothing is held there any more
        except OSError:
            break
        folder = folder.parent
    return replaced, back


def note_translations(old: Path, folder: Path, base: str, lang: str, everything: bool) -> int:
    """Note the translations that were made from the transcript OLD is the
    copy of, so a redo makes them again from the new one. Those the agent or a
    cloud model made only with EVERYTHING. Returns how many."""
    noted = 0
    for sibling in beside(folder / f"{base}.{lang}.srt", base, lang):
        try:
            if redo.known_local(str(sibling)) or (not everything and redo.settled(str(sibling))):
                continue
            if redo.follows(str(old), str(sibling)):
                redo.record(str(sibling), "local", note=NOTE)
                noted += 1
        except (OSError, ValueError):
            continue
    return noted


def newer_siblings(transcript: Path, base: str, lang: str, since: float) -> list[Path]:
    """Subtitles of the same video in another language, written since SINCE:
    what the run made when the audio turned out not to be in LANG."""
    return [sibling for sibling in beside(transcript, base, lang) if sibling.stat().st_mtime >= since - 2]


def outcome(item: dict, base: str, lang: str) -> tuple[str, str]:
    """(DONE | LEFT | AGAIN, what happened) for a video just transcribed again."""
    transcript, kept = Path(item["transcript"]), Path(item["kept"])
    old = cues(hf.read_text(kept))
    # Only a transcript in other letters is taken away when the audio turns
    # out to be in another language. One that merely reads like another
    # language may still be the speech model's rendering of it in LANG.
    wrong_letters = other_script(old, lang)
    replaced, back = release(item)
    also = ""
    if replaced:
        also += f"; the {', '.join(replaced)} that was there before, PlexMind's own, is kept in {kept.parent}"
    if back:
        also += f"; {', '.join(back)}, which is not PlexMind's own, is back in its place"
    if transcript.is_file() and hf.signature(transcript) != item.get("stamp"):
        new, had = weight(cues(hf.read_text(transcript))), weight(old)
        if not other_language(old, lang) and new < MUCH_SHORTER * had:     # a transcript in the wrong language is no yardstick
            aside = set_aside(transcript, item["kept_as"], "not-taken")
            shutil.copy2(kept, transcript)
            return LEFT, (f"the new transcript has less than half the old one's text ({new} letters against {had}); "
                          f"the old one is back in its place and the new one is kept as {aside}{also}")
        return DONE, f"made again; the old transcript is kept as {kept}{also}"
    if back:
        # The new transcript came out under a name where a subtitle that is
        # not PlexMind's own sits. That one stays; there is nothing to try again.
        if not transcript.is_file():
            shutil.copy2(kept, transcript)
        return LEFT, (f"its audio is not {lang}, and {', '.join(back)} beside it is not PlexMind's own: that one is back in "
                      f"its place, and what the run wrote is kept under {away_dir() / 'not-taken'}")
    others = newer_siblings(transcript, base, lang, float(item.get("began", time.time())))
    if others:
        names = ", ".join(path.name for path in others)
        if transcript.is_file():
            if wrong_letters:
                if kept.stat().st_size != transcript.stat().st_size:
                    raise OSError("the copy of the old transcript is not whole")
                os.remove(transcript)
                return DONE, (f"its audio is not {lang}: the new transcript is {names}. The old one was not in {lang} "
                              f"either; it no longer sits beside the video and is kept as {kept}{also}")
            # The old one was made of the same speech before its language was
            # known. Where the translation job makes a LANG subtitle from the
            # new transcript, that takes its place (foreign_transcript.py).
            until = ""
            if foreign_transcript.made_in(lang) and not foreign_transcript.gives_way(str(transcript)):
                until = f", until the translation job has made a {lang} subtitle from the new transcript"
            return DONE, f"its audio is not {lang}: the new transcript is {names}. The old {lang} one stays beside it{until}{also}"
        if not wrong_letters:
            shutil.copy2(kept, transcript)
            return DONE, f"the new transcript is {names}. No new {lang} one came out, so the old one is back in its place{also}"
        return DONE, f"the new transcript is {names}. The old one, which was not in {lang}, is kept as {kept}{also}"
    if not transcript.is_file():
        shutil.copy2(kept, transcript)       # a video is never left with less than it had
    return AGAIN, "no new transcript came out; the old one stays"


def finish(state: dict, item: dict, video: str, verdict: str, note: str) -> str:
    """Write down how a try ended. Returns the note, with what follows from it."""
    now = int(time.time())
    if verdict == DONE:
        transcript = Path(item["transcript"])
        base = os.path.splitext(os.path.basename(video))[0]
        noted = note_translations(Path(item["kept"]), transcript.parent, base, hf.language(), note_everything())
        item.update(state=DONE, note=note, at=now, noted=noted)
        if noted:
            note += f"; {noted} translation(s) made from the old one noted for the redo"
    elif verdict == LEFT:
        item.update(state=LEFT, note=note, at=now)
    else:
        item["tries"] = int(item.get("tries", 0)) + 1
        if item["tries"] >= MAX_TRIES:
            item.update(state=LEFT, note=note, at=now)
            note += f"; left as it is after {MAX_TRIES} tries"
        else:
            note += "; it is tried once more on a later run"
    save_state(state)
    return note


def begin(video: str, out=print) -> bool:
    """Get VIDEO ready to be transcribed again: its transcript is copied
    aside. False, saying why, when it is not to be transcribed."""
    state = load_state()
    item = state["items"].get(video)
    if not item or item.get("state") != WAITING:
        out("it is not on the queue")
        return False
    transcript = Path(item["transcript"])

    def leave(why: str) -> bool:
        item.update(state=LEFT, note=why, at=int(time.time()))
        save_state(state)
        out(why)
        return False

    if not os.path.isfile(video):
        return leave("its video is no longer there")
    if not transcript.is_file():
        return leave("its transcript is no longer beside the video")
    if str(transcript) in state["keep"] or str(transcript) in hf.load_state()["keep"]:
        return leave(hf.PUT_BACK)
    try:
        status, text = os.stat(transcript), hf.read_text(transcript)
    except OSError as exc:
        return leave(f"its transcript could not be read ({type(exc).__name__})")
    if int(status.st_mtime) != item.get("written") and status.st_mtime >= float(item.get("before", 0)):
        # A run that was stopped between the copy and the look at the result
        # may have finished the transcript already.
        if item.get("kept") and item.get("began") and os.path.isfile(item["kept"]) \
                and status.st_mtime >= float(item["began"]) - 2 and hf.is_plexmind(text):
            try:
                release(item)
            except OSError:
                pass                       # what was held stays under in-progress
            out(finish(state, item, video, DONE, f"made again by a run that was stopped; the old transcript is kept as {item['kept']}"))
            return False
        return leave("its transcript was written again since it was queued")
    if not hf.is_plexmind(text) or hf.markup_share(text) >= hf.MAX_MARKUP:
        return leave("a subtitle that is not PlexMind's own has taken the transcript's place")
    base = os.path.splitext(os.path.basename(video))[0]
    try:
        release(item)                      # what a try that was stopped left held
        kept = keep(transcript, item["kept_as"])
        hold(item, base, hf.language())
    except OSError as exc:
        out(finish(state, item, video, AGAIN, f"the old transcript could not be copied aside ({type(exc).__name__}: {exc})"))
        return False
    item.update(kept=str(kept), began=int(time.time()), stamp=hf.signature(transcript))
    save_state(state)
    return True


def settle(video: str, out=print) -> bool:
    """Look at what the transcription of VIDEO left. True when it was made again."""
    state = load_state()
    item = state["items"].get(video)
    if not item or item.get("state") != WAITING or not item.get("kept") or not item.get("began"):
        out("it was not being made again")
        return False
    base = os.path.splitext(os.path.basename(video))[0]
    try:
        verdict, note = outcome(item, base, hf.language())
    except (OSError, ValueError) as exc:
        verdict, note = AGAIN, f"what came out could not be looked at ({type(exc).__name__}: {exc})"
    item.pop("began", None)
    out(finish(state, item, video, verdict, note))
    return verdict == DONE


def is_waiting(path: str) -> bool:
    """True when PATH is a transcript, or its video, that waits to be made again."""
    return any(item.get("state") == WAITING and path in (video, item["transcript"])
               for video, item in load_state()["items"].items())


def status(out=print) -> None:
    items = load_state()["items"]
    counts = {name: sum(item.get("state") == name for item in items.values()) for name in (WAITING, DONE, LEFT, BACK)}
    out(f"{PREFIX} {counts[WAITING]} wait to be made again, {counts[DONE]} were made again, "
        f"{counts[LEFT]} were left as they are, {counts[BACK]} were put back by hand.")
    for _video, item in sorted(items.items()):
        if item.get("state") == LEFT:
            out(f"{PREFIX} left as it is: {item['transcript']} ({item.get('note', 'no reason noted')})")


def stop(out=print) -> int:
    state = load_state()
    waiting = [video for video, item in state["items"].items() if item.get("state") == WAITING]
    for video in waiting:
        del state["items"][video]
    save_state(state)
    out(f"{PREFIX} {len(waiting)} transcript(s) taken off the queue; they stay as they are. "
        f"Those made again already stay as they are too.")
    return len(waiting)


def restore(wanted: list[str], out=print) -> int:
    """Put old transcripts back in place of the new ones. Returns how many
    could not be put back."""
    state = load_state()
    made = {item["transcript"]: item for item in state["items"].values()
            if item.get("state") == DONE and item.get("kept")}
    problems = back = 0
    for original in (wanted or sorted(made)):
        item = made.get(original)
        if not item or not os.path.isfile(item["kept"]):
            if wanted:
                out(f"{PREFIX} {original} is not among the transcripts made again.")
                problems += 1
            continue
        try:
            if os.path.isfile(original):
                set_aside(Path(original), item["kept_as"], "made-again")
            os.makedirs(os.path.dirname(original), exist_ok=True)
            shutil.move(item["kept"], original)
            # The other subtitles the run replaced go back with it: for each,
            # the copy kept first (a try that was stopped may have kept two).
            first = set()
            for other in item.get("replaced", []):
                if other["path"] in first or not os.path.isfile(other["kept"]):
                    continue
                first.add(other["path"])
                if os.path.isfile(other["path"]):
                    set_aside(Path(other["path"]), str(Path(item["kept_as"]).parent / Path(other["path"]).name), "made-again")
                shutil.move(other["kept"], other["path"])
        except OSError as exc:
            out(f"{PREFIX} could not put {original} back: {type(exc).__name__}: {exc}")
            problems += 1
            continue
        if original not in state["keep"]:
            state["keep"].append(original)
        item.update(state=BACK, at=int(time.time()))
        back += 1
        out(f"{PREFIX} put back {original}")
    save_state(state)
    out(f"{PREFIX} {back} old transcript(s) put back; the new ones are kept in {away_dir() / 'made-again'}. "
        f"They are left alone from now on.")
    return problems


def main(argv: list[str]) -> int:
    command, rest = (argv[1] if len(argv) > 1 else ""), argv[2:]
    if command in ("list", "queue") and len(rest) >= 2:
        before = parse_before(rest[0])
        roots = [item for item in rest[1:] if os.path.isdir(item)]   # a library folder that is not there is not walked
        if before is None:
            print(f"{PREFIX} {rest[0]!r} is not a day. Write it as 2026-12-25, or 2026-12-25T17:41 (UTC).")
            return 2
        if roots:
            print(f"TOTAL:{sweep(roots, before, command == 'queue')}")
            return 0
    if command == "status" and not rest:
        status()
        return 0
    if command == "stop" and not rest:
        stop()
        return 0
    if command == "restore":
        return 1 if restore(rest) else 0
    if command == "next" and len(rest) == 1 and rest[0].isdigit():
        waiting = lined_up(load_state())
        chosen = waiting[:int(rest[0])]
        if waiting:
            sys.stderr.write(f"{len(waiting)} older transcript(s) wait to be made again; {len(chosen)} of them in this run, "
                             f"after the videos that have no subtitle.")
        sys.stdout.buffer.write(b"".join(os.fsencode(video) + b"\0" for video, _item in chosen))
        return 0
    if command == "begin" and len(rest) == 1:
        return 0 if begin(rest[0]) else 1
    if command == "settle" and len(rest) == 1:
        return 0 if settle(rest[0]) else 1
    if command == "waiting" and len(rest) == 1:
        return 0 if is_waiting(rest[0]) else 1
    if command == "waiting" and not rest:
        sys.stdout.buffer.write(b"".join(os.fsencode(item["transcript"]) + b"\0" for _video, item in lined_up(load_state())))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
