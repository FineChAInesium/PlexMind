"""One job per video (scripts/video_claims.py): the claims the helpers written
in Python take while transcription runs beside a translation. That lib.sh
names the same file for the same video is tested where both run
(tests/test_side_by_side.sh)."""
import hashlib
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("video_claims_under_test", ROOT / "scripts" / "video_claims.py")
claims = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(claims)

# The jobs, and the locks they take, run in a Linux container.
on_linux = pytest.mark.skipif(os.name != "posix", reason="claims are file locks of the container the jobs run in")

FILM = "/media/movies/Film (2020)/Film (2020)"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.delenv("SIDE_BY_SIDE_JOBS", raising=False)
    monkeypatch.setenv("VIDEO_CLAIM_DIR", str(tmp_path / "claims"))
    return tmp_path / "claims"


def test_the_file_is_named_after_the_video(folder):
    assert claims.claim_file(FILM) == folder / hashlib.sha1(FILM.encode()).hexdigest()
    # A media folder given with a slash at its end makes paths with two.
    assert claims.claim_file("/media//movies/Film (2020)//Film (2020)") == claims.claim_file(FILM)
    assert claims.claim_file("/media/movies/Film (2020)/Film (2021)") != claims.claim_file(FILM)
    other = "/media/tv/節目/Season 01/節目 - S01E01"
    assert claims.claim_file(other).name == hashlib.sha1(other.encode("utf-8")).hexdigest()


def test_without_a_folder_of_its_own_the_claims_are_in_tmp(monkeypatch):
    monkeypatch.delenv("VIDEO_CLAIM_DIR", raising=False)
    assert claims.claim_dir() == Path("/tmp/plexmind_video_claims")
    monkeypatch.setenv("VIDEO_CLAIM_DIR", "")
    assert claims.claim_dir() == Path("/tmp/plexmind_video_claims")


@pytest.mark.parametrize("value,on", [(None, True), ("1", True), ("", True), ("yes", True),
                                      ("0", False), ("false", False), ("No", False), (" OFF ", False)])
def test_the_switch_is_read_as_the_jobs_read_it(monkeypatch, value, on):
    if value is None:
        monkeypatch.delenv("SIDE_BY_SIDE_JOBS", raising=False)
    else:
        monkeypatch.setenv("SIDE_BY_SIDE_JOBS", value)
    assert claims.side_by_side() is on


def test_where_no_second_job_runs_every_claim_is_granted_and_nothing_is_written(folder, monkeypatch):
    monkeypatch.setattr(claims, "fcntl", None)
    with claims.claim(FILM) as first, claims.claim(FILM) as second:
        assert first and second
    assert not folder.exists()


def test_a_claims_folder_that_cannot_be_made_stops_no_job(tmp_path, monkeypatch):
    (tmp_path / "taken").write_text("a file where the folder should be", encoding="utf-8")
    monkeypatch.setenv("VIDEO_CLAIM_DIR", str(tmp_path / "taken" / "claims"))
    with claims.claim(FILM) as mine:
        assert mine


@on_linux
def test_a_video_is_one_jobs_at_a_time(folder):
    with claims.claim(FILM) as mine:
        assert mine
        with claims.claim(FILM) as theirs:
            assert not theirs
        with claims.claim("/media//movies/Film (2020)/Film (2020)") as theirs:
            assert not theirs                      # the same video, its path written otherwise
        with claims.claim("/media/movies/Other (2021)/Other (2021)") as another:
            assert another                         # another video is nobody's
        with claims.claim(FILM) as theirs:
            assert not theirs                      # a refusal did not take the claim away
    with claims.claim(FILM) as mine:
        assert mine                                # let go of: anybody's again
    # Whatever the umask: a job running as another user must open them too.
    assert (folder.stat().st_mode & 0o1777) == 0o1777
    assert (claims.claim_file(FILM).stat().st_mode & 0o666) == 0o666


@on_linux
def test_switched_off_every_claim_is_granted(folder, monkeypatch):
    with claims.claim(FILM) as mine:
        assert mine
        monkeypatch.setenv("SIDE_BY_SIDE_JOBS", "0")
        with claims.claim(FILM) as theirs:
            assert theirs
    with claims.claim("/media/movies/Other (2021)/Other (2021)") as mine:
        assert mine
    assert not claims.claim_file("/media/movies/Other (2021)/Other (2021)").exists()


@on_linux
def test_a_claim_ends_with_the_process_that_holds_it(folder, tmp_path):
    held = tmp_path / "held"
    holder = subprocess.Popen([sys.executable, "-c", (
        "import sys, time\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import video_claims\n"
        "with video_claims.claim(sys.argv[2]) as mine:\n"
        "    open(sys.argv[3], 'w').write(str(mine))\n"
        "    time.sleep(600)\n"), str(ROOT / "scripts"), FILM, str(held)])
    try:
        deadline = time.monotonic() + 30
        while not (held.exists() and held.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert held.read_text() == "True"
        with claims.claim(FILM) as mine:
            assert not mine
    finally:
        holder.kill()                               # killed, not asked to let go
        holder.wait()
    with claims.claim(FILM) as mine:
        assert mine
