#!/usr/bin/env python3
"""
Readability fixes for PlexMind's own subtitles: how long a line stays on
screen, lines Whisper made up, and line breaks.

  subtitle_tidy.py english SRT [--keep-foreign-script]
      For a Whisper transcript, after resegmenting and before the readability
      formatter:
      - a short line Whisper stretched over silence or music ("Oh!" for 14
        seconds) is cut to the time it takes to read;
      - filler Whisper makes up over music ("Thank you.", "you") is dropped
        when it lasts long enough that nobody can have been saying it;
      - an English line with words in another script mixed in ("if your同
        forts Paper") is dropped: Whisper misheard music or crosstalk.
        --keep-foreign-script skips this (a transcript in another language).
      Prints how many lines changed.

  subtitle_tidy.py wrap SRT LANG
      Break each long line in two, without changing any timing: 16 characters
      a line for Chinese, 42 for other languages. Prints how many lines
      changed.

  subtitle_tidy.py library [--apply] [--watermark-only]
      One-time pass over PlexMind's existing subtitles (the ones with its
      watermark) in MOVIE_DIR and TV_DIR: `english` on each .en.srt, the same
      timing changes on its translations, then `wrap` on all of them. The
      legacy "Brought to you by Fine ChAInesium" watermark counts as
      PlexMind's, and its cue gets the current WATERMARK_TEXT (same timing). With
      --apply each changed file is first copied to
      DATA_DIR/quarantine/tidy-backups-<time>/; without it, only counts.
      --watermark-only changes nothing but the legacy watermark: in every
      .srt its line becomes WATERMARK_TEXT (a second one, in a file that
      already has a current watermark, is removed); every other byte stays.
"""
from __future__ import annotations

import os
import re
import shutil
import sys
import time
from pathlib import Path

# --- SRT ---------------------------------------------------------------------

_STAMP = re.compile(r"(\d+):(\d{2}):(\d{2})[,.](\d{1,3})")


def _seconds(stamp: str) -> float:
    m = _STAMP.search(stamp)
    if not m:
        raise ValueError(stamp)
    return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) + int(m[4].ljust(3, "0")) / 1000


def _stamp(value: float) -> str:
    ms = max(0, int(round(value * 1000)))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


_TIMING_LINE = re.compile(r"^\s*\d+:\d{2}:\d{2}[,.]\d{1,3}\s*-->\s*\d+:\d{2}:\d{2}[,.]\d{1,3}")


def _split_run_on(block: str) -> list[str]:
    """A block holding several cues with no blank line between them (some
    older translations): split it before each "number / timing" pair, so the
    numbers and timings do not end up on screen as text."""
    lines = block.split("\n")
    starts = [i for i in range(1, len(lines) - 1)
              if lines[i].strip().isdigit() and _TIMING_LINE.match(lines[i + 1])]
    if not starts or not any(_TIMING_LINE.match(line) for line in lines[:starts[0]]):
        return [block]
    edges = [0] + starts + [len(lines)]
    return ["\n".join(lines[a:b]) for a, b in zip(edges, edges[1:])]


# A cue whose text holds later cues inline, numbers and timings included
# ("你在做什麼？5600:03:59,120 --> 00:04:00,120嗎啡。"), from an older translator
# that let the model return SRT. The number is as short as the fixed-format
# timing after it allows.
_EMBEDDED = re.compile(r"(\d+?)\s*(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})")


def _unembed(cues: list[dict]) -> list[dict]:
    out, extra = [], []
    for cue in cues:
        body = "\n".join(cue["lines"])
        matches = list(_EMBEDDED.finditer(body))
        if not matches:
            out.append(cue)
            continue
        head = body[:matches[0].start()]
        if head.strip():
            out.append({**cue, "lines": [l for l in head.split("\n") if l.strip()]})
        for m, nxt in zip(matches, matches[1:] + [None]):
            text = body[m.end():nxt.start() if nxt else len(body)]
            lines = [l for l in text.split("\n") if l.strip()]
            if lines:
                extra.append({"start": _seconds(m[2]), "end": _seconds(m[3]), "lines": lines})
    starts = [c["start"] for c in out]
    for cue in extra:   # a cue that also exists on its own is kept once
        if not any(abs(s - cue["start"]) <= 0.05 for s in starts):
            out.append(cue)
            starts.append(cue["start"])
    return sorted(out, key=lambda c: c["start"]) if extra else out


def run_on(text: str) -> bool:
    """True if some cues in TEXT run together without a blank line, or hold
    other cues inline."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n[ \t]*\n", text.strip())
    if any(len(_split_run_on(block)) > 1 for block in blocks):
        return True
    return any(_EMBEDDED.search("\n".join(block.split("\n")[2:])) for block in blocks)


def parse(text: str) -> list[dict]:
    """Cues as {start, end, lines}; a cue keeps its own line breaks."""
    cues = []
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    blocks = [part for block in re.split(r"\n[ \t]*\n", text.strip()) for part in _split_run_on(block)]
    for block in blocks:
        lines = block.strip().split("\n")
        at = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if at is None:
            continue
        try:
            start, end = (_seconds(p) for p in lines[at].split("-->", 1))
        except ValueError:
            continue
        body = [line.rstrip() for line in lines[at + 1:] if line.strip()]
        if body:
            cues.append({"start": start, "end": end, "lines": body})
    return _unembed(cues)


def render(cues: list[dict]) -> str:
    return "".join(f"{n}\n{_stamp(c['start'])} --> {_stamp(c['end'])}\n" + "\n".join(c["lines"]) + "\n\n"
                   for n, c in enumerate(cues, 1))


def plain(cue: dict) -> str:
    return re.sub(r"<[^>]+>|\{[^}]*\}", "", " ".join(cue["lines"])).strip()


# The watermark PlexMind wrote before its rename, "{\an8}<i>Brought to you by
# Fine ChAInesium</i>". Many copies have a BEL (0x07) where "\a" was, or lost
# the "\a" altogether ("{n8}"), so the tag shows on screen, and older
# translations translated it ("Traído por Fine ChAInesium", "由 Fine ChAInesium
# 呈獻"). Found by the name, whatever became of the tag and the words.
LEGACY_WATERMARK = re.compile(r"fine\s*chainesium", re.I)
DEFAULT_WATERMARK_TEXT = "{\\an8}<i>Brought to you by PlexMind</i>"


def watermark_text() -> str:
    """The watermark cue's text now, as lib.sh writes it."""
    return os.getenv("WATERMARK_TEXT") or DEFAULT_WATERMARK_TEXT


def is_legacy_watermark_text(text: str) -> bool:
    return bool(LEGACY_WATERMARK.search(text))


def has_watermark(text: str) -> bool:
    """True if TEXT (a cue or a whole file) carries PlexMind's watermark,
    current or legacy."""
    search = (os.getenv("WATERMARK_SEARCH") or "PlexMind").strip().casefold()
    return (bool(search) and search in text.casefold()) or is_legacy_watermark_text(text)


def is_watermark(cue: dict) -> bool:
    return has_watermark(" ".join(cue["lines"]))


def repair_legacy_watermark(cues: list[dict]) -> tuple[list[dict], int]:
    """Give a legacy watermark cue the current WATERMARK_TEXT, keeping its
    timing; drop it instead if the file already has a current watermark.
    Every other cue is left as it is. Returns the cues and how many changed."""
    mark = [line for line in watermark_text().split("\n") if line.strip()]
    legacy = [any(is_legacy_watermark_text(line) for line in c["lines"]) and c["lines"] != mark for c in cues]
    if not any(legacy):
        return cues, 0
    kept = any(is_watermark(c) and not old for c, old in zip(cues, legacy))
    out = []
    for cue, old in zip(cues, legacy):
        if not old:
            out.append(cue)
            continue
        lines = []
        for line in cue["lines"]:
            if not is_legacy_watermark_text(line):
                lines.append(line)          # anything else in the cue stays
            elif not kept:                  # the first one becomes the current watermark
                lines += mark
                kept = True
        if lines:
            out.append({**cue, "lines": lines})
    return out, sum(legacy)


def styled(cue: dict) -> bool:
    """Positioned or otherwise styled text is left exactly as it is."""
    return "{\\" in " ".join(cue["lines"])


# --- display time --------------------------------------------------------------

def reading_seconds(text: str) -> float:
    """Longest a line may stay up: generous, so slow real speech is not cut
    short, but nowhere near the 10-30 s Whisper gives a line over music."""
    chars = len(re.sub(r"\s", "", text))
    if re.search(r"[　-鿿가-힯]", text):
        chars *= 2.5          # a CJK character carries about a word's worth
    return max(5.0, 2.0 + chars / 6)


# Whisper's stock inventions over music and silence. Only dropped when the line
# lasts FILLER_SECONDS or more: nobody takes that long to say "Thank you."
FILLER = re.compile(r"""^\W*(?:
      thank\s+you(?:\s+(?:so|very)\s+much)?(?:\s+for\s+watching)?
    | thanks(?:\s+for\s+watching)?
    | you(?![!?])          # Whisper's stray "you", not a shouted "You!"
    | bye(?:[\s-]+bye)?
    | please\s+subscribe.*
    | subtitles?\s+by.*
    | (?:transcribed|captioned|translated)\s+by.*
    | .*amara\.org.*
)\W*$""", re.I | re.X)
FILLER_SECONDS = 8.0

# Captioning credits Whisper copies from its training data. Nobody in a scene
# says them, so they go however short they are. ("Translated by ..." can be a
# line of dialogue, so it stays under FILLER.)
CREDIT = re.compile(r"""^\W*(?:
      (?:transcription|transcribed|transcript|captions?|captioned|captioning|subtitles?|subtitled|subtitling)
          \s+(?:by|provided\s+by|made\s+by)\b.*
    | .*\b(?:amara\.org|castingwords|opensubtitles|rev\.com)\b.*
)$""", re.I | re.X)

# Scripts that do not belong inside an English line. A transcript is only ever
# all Latin or mostly one other script; a mix within one line is noise.
# Greek, Cyrillic, Hebrew and Arabic, Thai, Japanese kana, Chinese, Korean, and
# the replacement character, which Whisper emits for a broken multibyte one.
OTHER_SCRIPT = re.compile(r"[Ͱ-ϿЀ-ӿ֐-ۿ฀-๿぀-ヿ"
                          r"㐀-鿿가-힯�]")


_OTHER = OTHER_SCRIPT.pattern[1:-1]
GLUED = re.compile(rf"[A-Za-z][{_OTHER}]|[{_OTHER}][A-Za-z]")


def garbled(text: str, strict: bool = True) -> bool:
    """Another script inside an English transcript line: mixed with English
    words ("Ties of天下 and Ferris") or on its own ("是啊!"). Not strict, for
    files that may not be Whisper's (a downloaded subtitle can carry a sign's
    real text, "東京 (Tokyo)"): only another script glued to English letters
    ("the一点", "Square笑"), which no person types."""
    if not OTHER_SCRIPT.search(text):
        return False
    return True if strict else bool(GLUED.search(text))


def tidy_english(cues: list[dict], drop_foreign_script: bool = True, strict: bool = True) -> tuple[list[dict], dict]:
    """Returns the new cues and {original start: new end or None (dropped)}."""
    out, changes = [], {}
    for cue in cues:
        if is_watermark(cue) or styled(cue):
            out.append(cue)
            continue
        text = plain(cue)
        duration = cue["end"] - cue["start"]
        if ((duration >= FILLER_SECONDS and FILLER.match(text)) or CREDIT.match(text)
                or (drop_foreign_script and garbled(text, strict))):
            changes[round(cue["start"], 3)] = None
            continue
        limit = reading_seconds(text)
        if duration > limit + 0.01:   # a line trimmed before reads back a hair over
            limit = round(limit, 3)
            cue = {**cue, "end": cue["start"] + limit}
            changes[round(cue["start"], 3)] = cue["end"]
        out.append(cue)
    return out, changes


def apply_changes(cues: list[dict], changes: dict) -> tuple[list[dict], int]:
    """Give a translation the same timing changes as its English: a line that
    starts with a dropped English line is dropped, one that starts with a
    shortened line ends with it."""
    if not changes:
        return cues, 0
    keys = sorted(changes)
    out, changed = [], 0

    def find(start: float):
        import bisect
        i = bisect.bisect_left(keys, start - 0.05)
        return keys[i] if i < len(keys) and abs(keys[i] - start) <= 0.05 else None

    for cue in cues:
        key = None if is_watermark(cue) else find(cue["start"])
        if key is None:
            out.append(cue)
            continue
        changed += 1
        if changes[key] is None:
            continue
        if cue["end"] > changes[key]:
            cue = {**cue, "end": changes[key]}
        out.append(cue)
    return out, changed


# --- line breaks -----------------------------------------------------------------

CJK = re.compile(r"[　-鿿＀-￯]")
CJK_BREAK_AFTER = "，。！？、；：…」』）"


def _width(text: str) -> int:
    return len(text.replace(" ", "")) if CJK.search(text) else len(text)


def _split_cjk(text: str) -> list[str]:
    middle = len(text) / 2
    best, best_score = None, None
    for i in range(1, len(text)):
        a, b = text[i - 1], text[i]
        if re.match(r"[A-Za-z0-9]", a) and re.match(r"[A-Za-z0-9]", b):
            continue   # never inside a Latin word or number
        if a in CJK_BREAK_AFTER or a == " " or b == " ":
            score = abs(i - middle)
        else:
            score = abs(i - middle) + 4       # a plain character boundary is the fallback
        if best_score is None or score < best_score:
            best, best_score = i, score
    if best is None:
        return [text]
    first, second = text[:best].strip(), text[best:].strip()
    # Chinese subtitles drop a comma that ends a line.
    first = first[:-1] if first.endswith("，") else first
    return [line for line in (first, second) if line]


def _split_words(text: str) -> list[str]:
    words = text.split()
    if len(words) < 2:
        return [text]
    middle = len(text) / 2
    best, best_score, pos = None, None, 0
    for i in range(1, len(words)):
        pos += len(words[i - 1]) + 1
        score = abs(pos - middle)
        if re.search(r"[,.;:?!]$", words[i - 1]):
            score -= 6        # prefer a break after punctuation
        if len(words[i - 1]) <= 3 and words[i - 1].lower() in {"a", "an", "the", "to", "of", "and", "or", "in", "on", "el", "la", "los", "las", "un", "una", "de", "y", "a", "en", "que", "por"}:
            score += 8        # don't end a line on "the" or "de"
        if best_score is None or score < best_score:
            best, best_score = i, score
    return [" ".join(words[:best]), " ".join(words[best:])]


def wrap_lines(lines: list[str], lang: str) -> list[str]:
    """At most two lines, each within the limit where possible; dialogue
    lines ("- Hi." / "- Hey.") and styled text keep their own breaks."""
    limit = 16 if lang.lower().startswith("zh") else 42
    if len(lines) <= 2 and all(_width(line) <= limit for line in lines):
        return lines
    if any(line.lstrip().startswith(("-", "–", "—")) for line in lines) or any("{\\" in line for line in lines):
        return lines
    joined = "".join if lang.lower().startswith("zh") else " ".join
    text = joined(line.strip() for line in lines)
    italic = text.startswith("<i>") and text.endswith("</i>") and text.count("<") == 2
    if italic:
        text = text[3:-4]
    elif "<" in text:
        return lines
    if _width(text) <= limit:
        new = [text]
    else:
        new = _split_cjk(text) if lang.lower().startswith("zh") else _split_words(text)
        if len(lines) == 2 and max(map(_width, new)) >= max(map(_width, lines)):
            return lines      # already two rows, and splitting again would not make them shorter
    if italic:
        new = [f"<i>{line}</i>" for line in new]
    return new


def wrap(cues: list[dict], lang: str) -> tuple[list[dict], int]:
    out, changed = [], 0
    for cue in cues:
        if is_watermark(cue):
            out.append(cue)
            continue
        lines = wrap_lines(cue["lines"], lang)
        if lines != cue["lines"]:
            changed += 1
            cue = {**cue, "lines": lines}
        out.append(cue)
    return out, changed


# --- files -----------------------------------------------------------------------

def _read(path: str) -> list[dict]:
    with open(path, encoding="utf-8", errors="replace") as handle:
        return parse(handle.read())


def _write(path: str, cues: list[dict]) -> None:
    """Rewrite in place, so the file keeps its owner and permissions."""
    data = render(cues)
    with open(path, "r+", encoding="utf-8", newline="") as handle:
        handle.seek(0)
        handle.write(data)
        handle.truncate()


def lang_of(path: Path) -> str:
    parts = path.name.split(".")
    return parts[-2] if len(parts) >= 3 else ""


def library(apply: bool) -> int:
    roots = [Path(p) for p in (os.getenv("MOVIE_DIR", "/media/movies"), os.getenv("TV_DIR", "/media/tv")) if p]
    totals = {"english files": 0, "english lines dropped": 0, "english lines shortened": 0,
              "translation lines retimed or dropped": 0, "files rewrapped": 0, "lines rewrapped": 0,
              "files changed": 0, "files with run-together cues repaired": 0,
              "legacy watermarks replaced": 0}
    # Every file is copied here before it is rewritten, under its full path.
    handled: set = set()
    backup_dir = Path(os.getenv("DATA_DIR", "/app/data")) / "quarantine" / f"tidy-backups-{time.strftime('%Y%m%d-%H%M%S')}"
    for root in roots:
        for english in root.rglob("*.en.srt"):
            try:
                text = english.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if not has_watermark(text):
                continue
            stem = english.name[:-len(".en.srt")]
            if any(english.parent.glob(f"{glob_escape(stem)}.*.temp")):
                # A translation is being written from this English; changing it
                # now would make that translation's timing check fail.
                totals.setdefault("skipped (translation in progress)", 0)
                totals["skipped (translation in progress)"] += 1
                continue
            totals["english files"] += 1
            cues = parse(text)
            new, legacy = repair_legacy_watermark(cues)
            totals["legacy watermarks replaced"] += legacy
            new, changes = tidy_english(new, strict=False)
            totals["english lines dropped"] += sum(1 for v in changes.values() if v is None)
            totals["english lines shortened"] += sum(1 for v in changes.values() if v is not None)
            new, wrapped = wrap(new, "en")
            files = [(english, cues, new, bool(legacy) or bool(changes) or bool(wrapped) or run_on(text), wrapped)]
            for other in english.parent.glob(f"{glob_escape(stem)}.*.srt"):
                if other == english:
                    continue
                lang = lang_of(other)
                try:
                    other_text = other.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if not has_watermark(other_text):
                    continue   # not PlexMind's: leave it alone
                tcues = parse(other_text)
                tnew, tlegacy = repair_legacy_watermark(tcues)
                totals["legacy watermarks replaced"] += tlegacy
                tnew, retimed = apply_changes(tnew, changes)
                totals["translation lines retimed or dropped"] += retimed
                tnew, twrapped = wrap(tnew, lang)
                files.append((other, tcues, tnew, bool(tlegacy) or bool(retimed) or bool(twrapped) or run_on(other_text), twrapped))
            handled.update(p for p, *_ in files)
            for path, old, new_cues, changed, wrapped_count in files:
                if wrapped_count:
                    totals["files rewrapped"] += 1
                    totals["lines rewrapped"] += wrapped_count
                if changed and new_cues:
                    totals["files changed"] += 1
                    if run_on(path.read_text(encoding="utf-8", errors="replace")):
                        totals["files with run-together cues repaired"] += 1
                    if apply:
                        try:
                            backup = backup_dir / path.relative_to(path.anchor)
                            backup.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(path, backup)
                            _write(str(path), new_cues)
                        except OSError as exc:
                            print(f"could not write {path}: {exc}", file=sys.stderr)
    # PlexMind translations of a downloaded English subtitle (no watermark on
    # the English): no timing to carry over, but they still get line breaks
    # and run-together cues repaired.
    for root in roots:
        for path in root.rglob("*.srt"):
            lang = lang_of(path)
            if lang in ("en", "") or path in handled or "ai-" in lang:
                continue
            stem = path.name[:-len(f".{lang}.srt")]
            if any(path.parent.glob(f"{glob_escape(stem)}.*.temp")):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if not has_watermark(text):
                continue
            new_cues, legacy = repair_legacy_watermark(parse(text))
            new_cues, wrapped = wrap(new_cues, lang)
            repaired = run_on(text)
            if not (legacy or wrapped or repaired) or not new_cues:
                continue
            totals["legacy watermarks replaced"] += legacy
            totals["files rewrapped"] += bool(wrapped)
            totals["lines rewrapped"] += wrapped
            totals["files changed"] += 1
            totals["files with run-together cues repaired"] += repaired
            if apply:
                try:
                    backup = backup_dir / path.relative_to(path.anchor)
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, backup)
                    _write(str(path), new_cues)
                except OSError as exc:
                    print(f"could not write {path}: {exc}", file=sys.stderr)
    for key, value in totals.items():
        print(f"{key}: {value}")
    print(f"applied; originals copied to {backup_dir}" if apply else "dry run: nothing written")
    return 0


def replace_legacy_watermark_text(text: str) -> tuple[str, int, int]:
    """TEXT (a whole .srt) with each legacy watermark cue's text replaced by
    WATERMARK_TEXT, its number and timing as they were; a legacy cue in a file
    that already has a current watermark, or after the first, is removed.
    Everything else is kept byte for byte. Returns (text, replaced, removed)."""
    search = (os.getenv("WATERMARK_SEARCH") or "PlexMind").strip().casefold()
    have_current = bool(search) and search in text.casefold()
    parts = re.split(r"(\r?\n[ \t]*\r?\n)", text)    # blocks, with the blank lines between them
    nl = "\r\n" if "\r\n" in text else "\n"
    out: list[str] = []
    replaced = removed = 0
    for i in range(0, len(parts), 2):
        block, sep = parts[i], parts[i + 1] if i + 1 < len(parts) else ""
        lines = block.split(nl) if nl in block else block.split("\n")
        at = next((n for n, line in enumerate(lines) if "-->" in line), None)
        if at is None or not any(is_legacy_watermark_text(line) for line in lines[at + 1:]):
            out.append(block + sep)
            continue
        mark = [] if have_current else [line for line in watermark_text().split("\n") if line.strip()]
        body = []
        for line in lines[at + 1:]:
            if is_legacy_watermark_text(line):
                body += mark
                mark = []
            else:
                body.append(line)
        if any(line.strip() for line in body):
            out.append(nl.join(lines[:at + 1] + body) + sep)
        if have_current:
            removed += 1                 # nothing else in it: the block goes, blank line and all
        else:
            replaced += 1
            have_current = True
    return "".join(out), replaced, removed


def library_watermarks(apply: bool) -> int:
    """The legacy watermark repair alone, over every .srt in MOVIE_DIR and
    TV_DIR. A changed file is first copied to DATA_DIR/quarantine/."""
    roots = [Path(p) for p in (os.getenv("MOVIE_DIR", "/media/movies"), os.getenv("TV_DIR", "/media/tv")) if p]
    backup_dir = Path(os.getenv("DATA_DIR", "/app/data")) / "quarantine" / f"watermark-backups-{time.strftime('%Y%m%d-%H%M%S')}"
    totals = {"files with a legacy watermark": 0, "legacy watermarks replaced": 0,
              "duplicate legacy watermarks removed": 0, "skipped (translation in progress)": 0}
    by_lang: dict[str, int] = {}
    for root in roots:
        for path in root.rglob("*.srt"):
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            if b"chainesium" not in raw.lower():
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                print(f"not UTF-8, left as is: {path}", file=sys.stderr)
                continue
            new, replaced, removed = replace_legacy_watermark_text(text)
            if new == text:
                continue
            lang = lang_of(path)
            stem = path.name[:-len(f".{lang}.srt")] if lang else path.name[:-len(".srt")]
            if any(path.parent.glob(f"{glob_escape(stem)}.*.temp")):
                totals["skipped (translation in progress)"] += 1
                continue
            totals["files with a legacy watermark"] += 1
            totals["legacy watermarks replaced"] += replaced
            totals["duplicate legacy watermarks removed"] += removed
            by_lang[lang] = by_lang.get(lang, 0) + 1
            if apply:
                try:
                    backup = backup_dir / path.relative_to(path.anchor)
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, backup)
                    with open(path, "r+b") as handle:      # in place: keeps owner and mode
                        handle.write(new.encode("utf-8"))
                        handle.truncate()
                except OSError as exc:
                    print(f"could not write {path}: {exc}", file=sys.stderr)
    for key, value in totals.items():
        print(f"{key}: {value}")
    print("by language: " + ", ".join(f"{k or '?'} {v}" for k, v in sorted(by_lang.items(), key=lambda kv: -kv[1])))
    print(f"applied; originals copied to {backup_dir}" if apply else "dry run: nothing written")
    return 0


def glob_escape(text: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", text)


def main(argv: list[str]) -> int:
    if len(argv) in (3, 4) and argv[1] == "english":
        cues = _read(argv[2])
        new, changes = tidy_english(cues, drop_foreign_script="--keep-foreign-script" not in argv)
        if changes and new:
            _write(argv[2], new)
        print(len(changes))
        return 0
    if len(argv) == 4 and argv[1] == "wrap":
        cues = _read(argv[2])
        new, changed = wrap(cues, argv[3])
        if changed:
            _write(argv[2], new)
        print(changed)
        return 0
    if 2 <= len(argv) <= 4 and argv[1] == "library" and set(argv[2:]) <= {"--apply", "--watermark-only"}:
        if "--watermark-only" in argv:
            return library_watermarks("--apply" in argv)
        return library("--apply" in argv)
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
