#!/usr/bin/env python3
"""
Films and shows in another language.

Transcription writes speech down in its own language: a Japanese episode gets
Title.ja.srt. So that people can follow it, the translation job makes
subtitles from that transcript: one in the language chosen for such videos
(English until changed on the dashboard's Translate page, or with
FOREIGN_INTO), and one in each translation language, each straight from the
transcript and not from one another. "off" leaves such videos as transcribed.

Nothing about a subtitle file says whether it was heard or translated, so the
transcripts are noted here as transcription makes them
(DATA_DIR/foreign_transcripts.json). A subtitle PlexMind made of the same
speech before it knew the language (an older "English" transcript of a
Japanese episode) is noted as one that gives way: the translation of the new
transcript takes its place, and a copy of it is kept.

  foreign_transcript.py note TRANSCRIPT...
      Note each TRANSCRIPT (Title.<language>.srt) as a transcript of speech in
      the language in its name. transcribe.sh does this for each one it
      makes. By hand for one made before PlexMind kept this note.
  foreign_transcript.py forget FILE...
      Take back what is noted about each FILE.
  foreign_transcript.py gives-way SUBTITLE...
      Note that each SUBTITLE is PlexMind's own older work that gives way to
      a translation of the transcript beside it. transcript_redo.py does this.
      By hand for one from before.
  foreign_transcript.py show
      What is noted, for people.
  foreign_transcript.py into
      The language chosen for such videos, or "off".

For translate.sh, each entry ended by a NUL:
  foreign_transcript.py list           "LANGUAGE<TAB>TRANSCRIPT" for every noted
                                       transcript that is still there
  foreign_transcript.py giving-way     every subtitle that still gives way
  foreign_transcript.py replaces FILE  exit 0 when FILE still gives way
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

OFF = ("off", "0", "no", "none", "false")
_TAG = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?")
_NAME = re.compile(r"\.([A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?)\.srt$", re.I)
# Said and exit 0: there is nothing to note, and nothing went wrong.
NOT_NEEDED = "it is in the language subtitles are translated from"


def data_dir() -> Path:
    return Path(os.getenv("DATA_DIR", "/app/data"))


def record_path() -> Path:
    return data_dir() / "foreign_transcripts.json"


def _settings() -> dict:
    try:
        data = json.loads((data_dir() / "translation_settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def source_language() -> str:
    """The language subtitles are translated from (SOURCE_LANG, English)."""
    return (os.getenv("SOURCE_LANG") or "en").strip().lower() or "en"


def _base(code: str) -> str:
    code = code.split("-")[0].lower()
    return {"cmn": "zh"}.get(code, code)     # Mandarin is filed as zh


def same_language(one: str, other: str) -> bool:
    """zh-TW is zh; es-MX is es."""
    return bool(one) and bool(other) and _base(one) == _base(other)


def into() -> str:
    """The language chosen for videos in another language; "" when off."""
    value = str(_settings().get("foreign_into") or os.getenv("FOREIGN_INTO") or source_language()).strip()
    if value.lower() in OFF:
        return ""
    return value if _TAG.fullmatch(value) else source_language()


def targets() -> list[str]:
    saved = _settings().get("target_languages")
    if isinstance(saved, list) and saved:
        return [str(item).strip() for item in saved if str(item).strip()]
    return [item.strip() for item in os.getenv("TARGET_LANGUAGES", "zh,es-MX").split(",") if item.strip()]


def made_in(lang: str) -> bool:
    """True when the translation job makes a LANG subtitle from a transcript
    of another language: the chosen language, or a translation language."""
    chosen = into()
    return bool(chosen) and any(same_language(lang, wanted) for wanted in [chosen, *targets()])


def language_of(name: str) -> str:
    """The language tag in a subtitle's name ("ja" for Title.ja.srt), or ""."""
    match = _NAME.search(name)
    return match.group(1).lower() if match else ""


def stamp(file: str) -> str:
    status = os.stat(file)
    return f"{status.st_size}:{int(status.st_mtime)}"


def _read() -> dict:
    try:
        value = json.loads(record_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        value = {}
    if not isinstance(value, dict):
        value = {}
    return {key: value[key] if isinstance(value.get(key), dict) else {} for key in ("transcripts", "gives_way")}


def _write(record: dict) -> None:
    path = record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False)
        os.chmod(temporary, 0o644)   # jobs run with umask 077; the other job reads this
        os.replace(temporary, path)
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


class _Lock:
    """One writer at a time: transcription notes while somebody notes by hand."""

    def __enter__(self):
        self.path = record_path().with_name(record_path().name + ".lock")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(200):
            try:
                self.path.mkdir()
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > 30:
                        self.path.rmdir()   # left by a process that died
                        continue
                except OSError:
                    pass
                time.sleep(0.05)
        raise OSError("the record of transcripts is busy")

    def __exit__(self, *_exc):
        try:
            self.path.rmdir()
        except OSError:
            pass


def why_not(transcript: str) -> str:
    """Why TRANSCRIPT is not a transcript to translate; "" when it is."""
    if "\t" in transcript or "\n" in transcript or "\0" in transcript:
        return "its path cannot be written on a line"
    lang = language_of(transcript)
    if not lang:
        return "its name does not end in .<language>.srt"
    if not os.path.isfile(transcript):
        return "it is not there"
    if same_language(lang, source_language()):
        return NOT_NEEDED
    return ""


def note(transcript: str) -> str:
    """Note TRANSCRIPT. Returns "" or why it was not noted."""
    reason = why_not(transcript)
    if reason:
        return reason
    try:
        with _Lock():
            record = _read()
            record["transcripts"][transcript] = {"lang": language_of(transcript), "at": int(time.time())}
            _write(record)
    except OSError as exc:
        return f"the note could not be written ({type(exc).__name__})"
    return ""


def _still(path: str, entry) -> bool:
    try:
        return isinstance(entry, dict) and bool(entry.get("stamp")) and entry["stamp"] == stamp(path)
    except OSError:
        return False


def gives_way(subtitle: str) -> str:
    """Note that SUBTITLE gives way to a translation of the transcript beside
    it. Its size and time go with the note, which stops counting once anything
    else writes the file. Returns "" or why it was not noted."""
    if "\t" in subtitle or "\n" in subtitle or "\0" in subtitle:
        return "its path cannot be written on a line"
    try:
        mark = stamp(subtitle)
        with _Lock():
            record = _read()
            # Notes that stopped counting are dropped as a new one is written.
            record["gives_way"] = {path: entry for path, entry in record["gives_way"].items() if _still(path, entry)}
            record["gives_way"][subtitle] = {"stamp": mark, "at": int(time.time())}
            _write(record)
    except OSError as exc:
        return f"it could not be noted ({type(exc).__name__})"
    return ""


def forget(wanted: list[str]) -> int:
    with _Lock():
        record = _read()
        gone = sum((record["transcripts"].pop(path, None) is not None) + (record["gives_way"].pop(path, None) is not None)
                   for path in wanted)
        if gone:
            _write(record)
    return gone


def noted() -> list[tuple[str, str]]:
    """(language, path) of every noted transcript that is still there."""
    return [(language_of(path), path) for path in sorted(_read()["transcripts"]) if not why_not(path)]


def giving_way() -> list[str]:
    """Every subtitle whose note still counts: the file is as it was noted."""
    return sorted(path for path, entry in _read()["gives_way"].items() if _still(path, entry))


def replaces(subtitle: str) -> bool:
    return _still(subtitle, _read()["gives_way"].get(subtitle))


def _nul(entries: list[str]) -> None:
    for entry in entries:
        sys.stdout.buffer.write(entry.encode("utf-8", "surrogateescape") + b"\0")


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    if command in ("note", "gives-way") and len(argv) > 2:
        failed = 0
        for file in argv[2:]:
            reason = note(file) if command == "note" else gives_way(file)
            print(f"{file}: {'not noted: ' + reason if reason else 'noted'}")
            failed += bool(reason) and reason != NOT_NEEDED
        return 1 if failed else 0
    if command == "forget" and len(argv) > 2:
        try:
            print(f"{forget(argv[2:])} note(s) taken back.")
        except OSError as exc:
            print(f"The notes could not be changed ({type(exc).__name__}).")
            return 1
        return 0
    if command == "list" and len(argv) == 2:
        _nul([f"{lang}\t{path}" for lang, path in noted()])
        return 0
    if command == "giving-way" and len(argv) == 2:
        _nul(giving_way())
        return 0
    if command == "replaces" and len(argv) == 3:
        return 0 if replaces(argv[2]) else 1
    if command == "into" and len(argv) == 2:
        print(into() or "off")
        return 0
    if command == "show" and len(argv) == 2:
        found, waiting = noted(), giving_way()
        for lang, path in found:
            print(f"{lang}\t{path}")
        for path in waiting:
            print(f"gives way\t{path}")
        chosen = into()
        print(f"{len(found)} transcript(s) of speech in another language are noted and still there; "
              f"{len(waiting)} older subtitle(s) give way to a translation. "
              + (f"Such videos get a subtitle in {chosen} and in each translation language."
                 if chosen else "The step is off: such videos stay as transcribed."))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
