#!/usr/bin/env python3
"""
Which of PlexMind's older translations the agent should make again, and a
record of what made each translation.

translate.sh only translates what is missing. With translation handed to the
agent and "redo" switched on (Settings, Cloud AI), a run goes on to replace
translations the local model made, for the episodes people are about to watch.
The translation that was there is copied aside first, never deleted.

A translation counts as a machine's when it follows its source cue for cue:
the source's cues are in it, with the same start times. PlexMind writes
translations that way, and a subtitle people made or timed does not come out
so. The watermark cue says nothing about who made a file: the watermark job
can stamp it on every subtitle. A translation whose source was replaced
since (transcribed again, or swapped for a downloaded one) no longer follows
it. It is still made again when the record says the local model made exactly
that file (the same size and time): PlexMind notes that for each translation
it publishes, and "again" notes it on the word of whoever runs it. Otherwise
it is left alone: nothing shows who made it.

  translation_redo.py record FILE BY [MODEL]
      Note that FILE, a translation just published, was made by BY: "local",
      "cloud" or "agent".
  translation_redo.py again TRANSLATION...
      Note that each TRANSLATION is PlexMind's own, made by the local model,
      though its source no longer shows it. The next redo that covers it makes
      it again. For translations made before PlexMind kept a record.
  translation_redo.py wanted SOURCE TRANSLATION
      Exit 0 when TRANSLATION should be made again from SOURCE; else print
      why not and exit 1.
  translation_redo.py settled TRANSLATION
      Exit 0, printing why, when TRANSLATION is known to be left alone without
      a look at its source; exit 1 when the source has to be looked at.
  translation_redo.py keep TRANSLATION
      Copy TRANSLATION aside before it is replaced. Prints where it went.
  translation_redo.py budget
      Exit 0 while the agent's allowance has room for redoing; else print why
      not and exit 1. Redoing stops well before new episodes would have to.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

import llm_route
import translation_cue

MAKERS = ("local", "cloud", "agent")
# These made a translation at least as well as the agent would: not redone.
GOOD_ENOUGH = ("cloud", "agent")
# Looked at and left alone, remembered with the file's size and time: the
# look, and pulling a source out of its video for it, is not repeated each run.
LEFT_ALONE = "other"
NOT_FOLLOWING = "not a cue-for-cue translation of its source: made by people, or its source was replaced since"
# Fewer cues than this says nothing about who made a file.
MIN_CUES = 5
# Share of the source's cue start times that must be in the translation. A
# later repair may have moved a few; a subtitle people made shares next to none.
SAME_TIMINGS = 0.9
# The translation may have this many times the source's cues: cleaning the
# source after it was translated removes cues from the source alone.
MOST_EXTRA_CUES = 1.25
# Redoing needs this much of the allowance left on top of the share the agent
# always leaves alone: new episodes come first, all week.
DEFAULT_MARGIN = 20
_TIMING = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})")


def data_dir() -> Path:
    return Path(os.getenv("DATA_DIR", "/app/data"))


def record_path() -> Path:
    return data_dir() / "translation_made.jsonl"


def keep_dir() -> Path:
    return Path(os.getenv("TRANSLATION_REDO_KEEP_DIR", str(data_dir() / "quarantine" / "translation-redo")))


def stamp(file: str) -> str:
    status = os.stat(file)
    return f"{status.st_size}:{int(status.st_mtime)}"


def record(file: str, by: str, model: str = "", note: str = "") -> None:
    """One line per translation published; the last line for a file counts.
    The file's size and time go with it, so the line stops speaking for the
    file once something else writes it."""
    if by not in MAKERS + (LEFT_ALONE,):
        raise ValueError(f"BY must be one of: {', '.join(MAKERS)}")
    entry = {"file": file, "by": by, "at": int(time.time())}
    if by == LEFT_ALONE:
        entry["stamp"] = stamp(file)
    else:
        if model:
            entry["model"] = model[:200]
        if note:
            entry["note"] = note[:200]
        try:
            entry["stamp"] = stamp(file)
        except OSError:
            pass  # still says who made it
    line = json.dumps(entry, ensure_ascii=False)
    path = record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")


def made_by(file: str) -> dict | None:
    """What the record says about FILE, or None when it says nothing."""
    found = None
    try:
        with open(record_path(), encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue  # a line cut short by a stopped run
                if isinstance(entry, dict) and entry.get("file") == file and entry.get("by") in MAKERS + (LEFT_ALONE,):
                    found = entry
    except OSError:
        return None
    return found


def cue_starts(path: str) -> list[int]:
    """Start time in milliseconds of every cue but the watermark."""
    with open(path, "rb") as handle:
        text = handle.read(20_000_000).decode("utf-8", "replace")
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    starts = []
    for block in re.split(r"\n{2,}", text):
        lines = block.strip().split("\n")
        for index, line in enumerate(lines[:3]):
            match = _TIMING.search(line)
            if match:
                if not translation_cue.is_passthrough("\n".join(lines[index + 1:])):
                    hours, minutes, seconds, millis = (int(part) for part in match.groups()[:4])
                    starts.append(((hours * 60 + minutes) * 60 + seconds) * 1000 + millis)
                break
    return starts


def follows(source: str, translation: str) -> bool:
    """True when TRANSLATION is SOURCE, or SOURCE before cues were cleaned
    out of it, translated cue for cue."""
    theirs, ours = set(cue_starts(source)), set(cue_starts(translation))
    if len(theirs) < MIN_CUES or not SAME_TIMINGS * len(theirs) <= len(ours) <= MOST_EXTRA_CUES * len(theirs):
        return False
    return len(theirs & ours) >= SAME_TIMINGS * len(theirs)


def known_local(translation: str) -> bool:
    """True when the record says the local model made exactly this file."""
    entry = made_by(translation)
    try:
        return bool(entry) and entry["by"] == "local" and entry.get("stamp") == stamp(translation)
    except OSError:
        return False


def make_again(translation: str) -> str:
    """Note, on the word of whoever asks, that TRANSLATION is the local
    model's, so the redo replaces it. "" or why it was not noted."""
    try:
        if len(cue_starts(translation)) < MIN_CUES:
            return "not a subtitle with enough cues to be a translation"
        record(translation, "local", note="said to be PlexMind's own")
    except OSError as exc:
        return f"cannot be read or noted ({type(exc).__name__})"
    return ""


def settled(translation: str) -> str:
    """Why TRANSLATION is left as it is whatever its source says; "" when the
    source has to be looked at."""
    entry = made_by(translation)
    if not entry:
        return ""
    if entry["by"] in GOOD_ENOUGH:
        return f"already made by {'the agent' if entry['by'] == 'agent' else 'a cloud model'}"
    if entry["by"] == LEFT_ALONE:
        try:
            return NOT_FOLLOWING if entry.get("stamp") == stamp(translation) else ""
        except OSError:
            return ""
    return ""


def why_not(source: str, translation: str) -> str:
    """Why TRANSLATION is left as it is; "" when it should be made again."""
    if not (os.path.isfile(source) and os.path.isfile(translation)):
        return "the source or the translation is not there"
    reason = settled(translation)
    if reason:
        return reason
    if known_local(translation):
        return ""
    try:
        if follows(source, translation):
            return ""
    except OSError as exc:
        return f"cannot be read ({type(exc).__name__})"
    try:
        record(translation, LEFT_ALONE)
    except OSError:
        pass  # only costs the same look next run
    return NOT_FOLLOWING


def keep(translation: str) -> Path:
    """Copy TRANSLATION aside, with its times, and note where it came from."""
    source = Path(translation)
    folder = keep_dir() / time.strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{hashlib.sha256(translation.encode('utf-8', 'surrogateescape')).hexdigest()[:16]}-{source.name}"
    if target.exists():
        target = target.with_name(f"{target.name}.{int(time.time())}")
    shutil.copy2(source, target)
    if target.stat().st_size != source.stat().st_size:
        target.unlink(missing_ok=True)
        raise OSError("the copy is not complete")
    with open(keep_dir() / "kept.log", "a", encoding="utf-8", newline="\n") as handle:
        handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{translation}\t{target}\n")
    return target


def margin() -> int:
    try:
        return max(0, min(75, int(os.getenv("AGENT_REDO_MARGIN_PCT", str(DEFAULT_MARGIN)))))
    except ValueError:
        return DEFAULT_MARGIN


def short_of_budget(status: dict | None = None, settings: dict | None = None) -> str:
    """Why redoing waits for the allowance; "" when it need not."""
    status = llm_route.agent_status() if status is None else status
    settings = llm_route.agent_route() if settings is None else settings
    allowance = status.get("allowance") or []
    if not status.get("present") or not allowance:
        return "the agent's allowance is not known"
    # The same group the agent's own check looks at (agent_runner.short_of_allowance).
    family = "claude" if settings["model"].lower().startswith(("claude", "gpt")) else "gemini"
    mine = [item for item in allowance if family in item["group"].lower()] or allowance
    floor = min(100, settings["reserve_pct"] + margin())
    low = [item for item in mine if item["remaining_pct"] < floor]
    if not low:
        return ""
    worst = min(low, key=lambda item: item["remaining_pct"])
    return (f"{worst['remaining_pct']}% of the {worst['window']} allowance is left; redoing waits until "
            f"{floor}% is, so new episodes come first")


def main(argv: list[str]) -> int:
    if len(argv) in (4, 5) and argv[1] == "record":
        try:
            if argv[3] not in MAKERS:
                raise ValueError(f"BY must be one of: {', '.join(MAKERS)}")
            record(argv[2], argv[3], argv[4] if len(argv) == 5 else "")
        except (OSError, ValueError) as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    if len(argv) >= 3 and argv[1] == "again":
        refused = 0
        for file in argv[2:]:
            problem = make_again(file)
            print(f"{file}: {problem or 'noted; the next redo that covers it makes it again'}")
            refused += bool(problem)
        return 1 if refused else 0
    if len(argv) == 4 and argv[1] == "wanted":
        reason = why_not(argv[2], argv[3])
        if reason:
            print(reason)
        return 1 if reason else 0
    if len(argv) == 3 and argv[1] == "settled":
        reason = settled(argv[2])
        if reason:
            print(reason)
        return 0 if reason else 1
    if len(argv) == 3 and argv[1] == "keep":
        try:
            print(keep(argv[2]))
        except OSError as exc:
            print(f"{type(exc).__name__}: {exc}")
            return 1
        return 0
    if argv[1:] == ["budget"]:
        reason = short_of_budget()
        if reason:
            print(reason)
        return 1 if reason else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
