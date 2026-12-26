#!/usr/bin/env python3
"""
A claim on one video, for the helpers written in Python.

Transcription and a translation that needs no GPU can run side by side
(SIDE_BY_SIDE_JOBS, on unless set to 0). What keeps the two from working on
the same video is a claim: a lock on an empty file named after the video,
held while a job writes, moves or replaces one of its subtitles. The one that
finds a video claimed leaves it for a later run.

lib.sh takes these claims for the jobs themselves (claim_video); this takes
the same ones for the passes a job hands to Python: the same folder, the same
file name for the same video, the same kind of lock. A claim ends with the
process that holds it, so a job that is killed leaves none behind, and the
files are never deleted.

    with video_claims.claim(video.with_suffix("")) as mine:
        if not mine:
            ...leave the video for a later run...

The video is named by its path without the extension (DIR/Title), which is
also what the names of its subtitles start with.
"""
from __future__ import annotations

import hashlib
import os
import re
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None
# The jobs run in a Linux container. Anywhere else (a test on Windows, where
# fcntl may be a stand-in) no second job runs beside this one.
if os.name != "posix":
    fcntl = None


def side_by_side() -> bool:
    """Whether two jobs may run side by side, read as lib.sh reads it."""
    return "".join(os.getenv("SIDE_BY_SIDE_JOBS", "1").split()).lower() not in ("0", "false", "no", "off")


def claim_dir() -> Path:
    return Path(os.getenv("VIDEO_CLAIM_DIR") or "/tmp/plexmind_video_claims")


def claim_file(base) -> Path:
    """The file that stands for the video BASE: named as lib.sh names it
    (a media folder given with a slash at its end makes paths with two)."""
    return claim_dir() / hashlib.sha1(re.sub(rb"/{2,}", b"/", os.fsencode(os.fspath(base)))).hexdigest()


@contextmanager
def claim(base):
    """Yields True while this process has the video BASE, and False when
    another job is working on it. Without SIDE_BY_SIDE_JOBS, and where the
    claim file cannot be opened, every claim is granted: the job then goes on
    as jobs did before there were claims."""
    if fcntl is None or not side_by_side():
        yield True
        return
    try:
        folder = claim_dir()
        if not folder.is_dir():
            folder.mkdir(parents=True, exist_ok=True)
            os.chmod(folder, 0o1777)
        descriptor = os.open(claim_file(base), os.O_RDWR | os.O_CREAT, 0o666)
    except OSError:
        yield True
        return
    try:
        os.fchmod(descriptor, 0o666)     # whatever the umask: the other job must open it too
    except (OSError, AttributeError):
        pass
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)
