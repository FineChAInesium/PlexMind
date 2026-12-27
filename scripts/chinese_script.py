#!/usr/bin/env python3
"""
Which characters a Chinese subtitle is written in: Traditional or Simplified.

The language code `zh` does not say. People who translate into Chinese choose
on the dashboard's Translate page (saved in translation_settings.json), or
the server sets CHINESE_SCRIPT. The choice covers every subtitle filed as
`zh`: translations, and Chinese speech PlexMind transcribes, which speech
models write in Simplified characters whatever was asked.

A code that names its own script or region keeps it: zh-TW, zh-HK, zh-MO and
zh-Hant are Traditional; zh-CN, zh-SG, zh-MY and zh-Hans are Simplified.

usage:
  chinese_script.py which LANG            prints traditional, simplified or nothing
  chinese_script.py convert FILE SCRIPT   rewrites FILE's lines in SCRIPT; prints the number of cues changed

Exit codes of convert: 0 done, 2 usage or unreadable file, 3 the converter
(the opencc-python-reimplemented package) is not installed.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

SCRIPTS = ("traditional", "simplified")
TAGS = {"tw": "traditional", "hk": "traditional", "mo": "traditional", "hant": "traditional",
        "cn": "simplified", "sg": "simplified", "my": "simplified", "hans": "simplified"}
# OpenCC's own names. Traditional comes out in the forms Taiwan teaches (裡,
# 為, 著), which is also what a model asked for Traditional Chinese writes.
PROFILES = {"traditional": "s2tw", "simplified": "tw2s"}
# The table that lists, for each character of the script being left, what it
# may become. A character that may stay itself is used by both scripts.
TABLES = {"traditional": "STCharacters.txt", "simplified": "TSCharacters.txt"}
OTHER = {"traditional": "simplified", "simplified": "traditional"}
TIMING = re.compile(r"^\s*\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}\s+-->\s+\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}")


def _valid(value) -> str:
    value = str(value or "").strip().lower()
    return value if value in SCRIPTS else ""


def _settings() -> dict:
    path = Path(os.getenv("DATA_DIR", "/app/data")) / "translation_settings.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _targets(settings: dict) -> list[str]:
    saved = settings.get("target_languages")
    if isinstance(saved, list) and saved:
        return [str(item).strip() for item in saved if str(item).strip()]
    return [item.strip() for item in os.getenv("TARGET_LANGUAGES", "zh,es-MX").split(",") if item.strip()]


def chosen() -> str:
    """The script for the plain code zh, or "" when nobody chose: text is
    then left the way it was written.

    The dashboard's choice counts while zh is a translation language, and is
    Traditional until changed there (what translation has always written).
    CHINESE_SCRIPT sets it for a server that does not translate into Chinese.
    """
    settings = _settings()
    server = _valid(os.getenv("CHINESE_SCRIPT"))
    if "zh" in _targets(settings):
        return _valid(settings.get("chinese_script")) or server or "traditional"
    return server


def script_for(lang: str) -> str:
    """traditional, simplified, or "" for a language that is not Chinese.
    Cantonese (yue) is written in the characters chosen for zh: its
    transcript is what the Chinese subtitle of a Cantonese video is made from."""
    base, _, rest = str(lang or "").strip().lower().partition("-")
    if base == "yue":
        return chosen()
    if base != "zh":
        return ""
    return chosen() if not rest else TAGS.get(rest, "")


class NoConverter(RuntimeError):
    pass


def _tools(script: str):
    """(convert a text into SCRIPT, the characters only the other script uses,
    the characters only SCRIPT uses)."""
    try:
        import opencc
        folder = Path(opencc.__file__).parent / "dictionary"

        def only(leaving: str, convert) -> frozenset:
            """The characters that mark a text as written in the script LEAVING:
            the table has no way for them to stay themselves, and the whole
            conversion changes them too. The second test matters: the table
            turns 床 and 群 into older forms that Taiwan's standard turns
            straight back, so they are everyday Traditional characters."""
            found = set()
            for line in (folder / TABLES[OTHER[leaving]]).read_text(encoding="utf-8").splitlines():
                key, tab, values = line.partition("\t")
                if tab and len(key) == 1 and key not in values.split(" ") and convert(key) != key:
                    found.add(key)
            return frozenset(found)

        into, back = opencc.OpenCC(PROFILES[script]).convert, opencc.OpenCC(PROFILES[OTHER[script]]).convert
        return into, only(OTHER[script], into), only(script, back)
    except Exception as exc:        # not installed, or not the package this was written for
        raise NoConverter(f"{type(exc).__name__}: {exc}") from exc


def convert_cues(cues: list[str], script: str) -> list[str]:
    """Each text of CUES in SCRIPT.

    A blanket conversion would harm text that is already right: a character
    both scripts use (里, 后, 干, 台, a surname like 于) has several readings,
    and a converter has to guess. So a cue is converted when it holds a
    character only the other script uses. A cue with no telling character
    either way goes with the file: converted when most of the file is in the
    other script (a transcript), left alone when it is not (a translation the
    model wrote in the right script, with a slip here and there).
    """
    convert, theirs, ours = _tools(script)
    count = lambda text, group: sum(1 for ch in text if ch in group)   # noqa: E731
    foreign = sum(count(cue, theirs) for cue in cues) > sum(count(cue, ours) for cue in cues)
    out = []
    for cue in cues:
        if count(cue, theirs) or (foreign and not count(cue, ours)):
            out.append(convert(cue))
        else:
            out.append(cue)
    return out


def convert_srt(text: str, script: str) -> tuple[str, int]:
    """(TEXT with its cue lines in SCRIPT, the number of cues changed). Cue
    numbers, times, tags and line ends are left as they are."""
    lines = text.splitlines(keepends=True)
    spans, start, inside = [], None, False
    for n, line in enumerate(lines):
        if TIMING.match(line):
            inside, start = True, n + 1
        elif inside and not line.strip():
            spans.append((start, n))
            inside = False
    if inside:
        spans.append((start, len(lines)))
    spans = [(a, b) for a, b in spans if b > a]
    cues = ["".join(lines[a:b]) for a, b in spans]
    made = convert_cues(cues, script)
    changed = 0
    for (a, b), old, new in zip(reversed(spans), reversed(cues), reversed(made)):
        if new != old and len(new.splitlines()) == len(old.splitlines()):
            lines[a:b] = new.splitlines(keepends=True)
            changed += 1
    return "".join(lines), changed


def convert_file(path: Path, script: str) -> int:
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    made, changed = convert_srt(text, script)
    if not changed:
        return 0
    handle, name = tempfile.mkstemp(prefix=".zh-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(made.encode("utf-8"))
        shutil.copymode(path, name)
        try:
            stat = path.stat()
            os.chown(name, stat.st_uid, stat.st_gid)
        except (AttributeError, OSError):
            pass
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.remove(name)
    return changed


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "which":
        found = script_for(argv[2])
        if found:
            print(found)
        return 0
    if len(argv) == 4 and argv[1] == "convert" and argv[3] in SCRIPTS:
        try:
            print(convert_file(Path(argv[2]), argv[3]))
        except NoConverter as exc:
            print(f"no converter ({exc})", file=sys.stderr)
            return 3
        except (OSError, UnicodeError) as exc:
            print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
