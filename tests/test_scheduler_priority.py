"""Transcription and the monthly recommendation batch pause a long translation
run instead of waiting behind it; translation resumes afterwards."""
import asyncio
import os
import time
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app import llama_lifecycle, llm_client, recommendation_jobs, scheduler

IDLE = {"vendor": "nvidia", "pct": 0, "probe_error": None}


class ControlPlane:
    """Fake scripts controller: a job holds its locks, as lib.sh takes them,
    until it is stopped."""

    def __init__(self, translating=True):
        self.translating = translating
        # A translation sent to the agent or a cloud API holds no GPU lock.
        self.translation_on_cloud = False
        # Set by a test for a transcription that is running; a launch alone
        # does not, so a test decides when "transcription" has finished.
        self.transcribing = False
        self.calls = []

    async def launch(self, job, *args):
        self.calls.append(("start", job))
        if job == "translate":
            self.translating = True
        return {"status": "started"}

    async def stop(self, job):
        self.calls.append(("stop", job))
        if job == "translate":
            self.translating = False
        return {"status": "stopping"}

    async def status(self, job):
        return {"running": (job == "translate" and self.translating) or (job == "transcribe" and self.transcribing)}

    def lock_holders(self, name):
        """How lib.sh's jobs hold the lock NAME: transcription and translation
        take the library together unless SIDE_BY_SIDE_JOBS is off."""
        if name == "plexmind_media_mutation.lock":
            if not (self.translating or self.transcribing):
                return None
            return "shared" if scheduler.side_by_side() else "alone"
        return "alone" if self.gpu_lock_held() else None

    def gpu_lock_held(self):
        return self.transcribing or (self.translating and not self.translation_on_cloud)


@pytest.fixture
def plane(tmp_path, monkeypatch):
    control = ControlPlane()
    monkeypatch.delenv("SIDE_BY_SIDE_JOBS", raising=False)
    with patch.object(scheduler, "SCHEDULE_STATE_PATH", tmp_path / "scheduler_state.json"), \
            patch.object(scheduler, "SENTINEL_PATH", str(tmp_path / "plexmind.running")), \
            patch.object(scheduler, "_SCRIPT_LAST_WINDOW", {}), \
            patch.object(scheduler, "_SCRIPT_LAUNCHER", control.launch), \
            patch.object(scheduler, "_SCRIPT_STOPPER", control.stop), \
            patch.object(scheduler, "_SCRIPT_STATUS", control.status), \
            patch.object(scheduler, "_lock_holders", control.lock_holders), \
            patch.object(scheduler, "_translation_needs_gpu", lambda: not control.translation_on_cloud), \
            patch.object(scheduler, "_gpu_lock_held", control.gpu_lock_held), \
            patch.object(scheduler, "_sustained_gpu_info", AsyncMock(return_value=IDLE)), \
            patch.object(scheduler, "TRANSCRIBE_START_HOUR", 0), \
            patch.object(scheduler, "TRANSCRIBE_END_HOUR", 0), \
            patch.object(llama_lifecycle, "reap_if_idle", MagicMock(return_value=True)) as reap:
        control.reap = reap
        yield control


def transcribe_tick():
    asyncio.run(scheduler._script_window_tick("transcribe", "Transcription", 0, 0, pauses_translation=True))


def translate_tick():
    asyncio.run(scheduler._script_window_tick("translate", "Translation", 0, 0))


def test_transcription_pauses_a_running_translation_and_frees_the_gpu(plane):
    transcribe_tick()
    assert plane.calls == [("stop", "translate"), ("start", "transcribe")]
    plane.reap.assert_called_once_with(None, 0)
    paused = scheduler._load_schedule_state()["translation_paused"]
    assert paused["for"] == "transcribe" and paused["window"] == scheduler._SCRIPT_LAST_WINDOW["transcribe"]


def test_transcription_waits_behind_other_media_jobs(plane):
    plane.translating = False
    with patch.object(scheduler, "_held_script_lock", return_value="plexmind_media_mutation.lock"):
        transcribe_tick()
    assert plane.calls == []
    assert "translation_paused" not in scheduler._load_schedule_state()


def test_paused_translation_resumes_after_transcription_and_only_then(plane):
    transcribe_tick()
    plane.calls.clear()
    # Transcription still holds the lock: no resume yet.
    with patch.object(scheduler, "_held_script_lock", return_value="plexmind_media_mutation.lock"):
        translate_tick()
    assert plane.calls == []
    translate_tick()
    assert plane.calls == [("start", "translate")]
    assert "translation_paused" not in scheduler._load_schedule_state()


def test_paused_translation_waits_for_the_recommendation_batch(plane, tmp_path):
    with patch.object(recommendation_jobs, "DATA_DIR", tmp_path), \
            patch.object(recommendation_jobs, "JOB_FILE", tmp_path / "jobs.json"), \
            patch.object(recommendation_jobs, "LOCK_FILE", tmp_path / "jobs.lock"), \
            patch.object(scheduler, "_RECOMMENDATION_LAUNCHER", recommendation_jobs.create):
        asyncio.run(scheduler._scheduled_run())
        paused = scheduler._load_schedule_state()["translation_paused"]
        assert plane.calls == [("stop", "translate")]
        assert recommendation_jobs.get(paused["job"])["status"] == "pending"
        translate_tick()
        assert plane.calls == [("stop", "translate")]
        recommendation_jobs.finish(paused["job"], "completed")
        translate_tick()
    assert plane.calls[-1] == ("start", "translate")


def test_a_user_stop_is_not_resumed(plane):
    transcribe_tick()
    scheduler.clear_translation_pause()
    plane.calls.clear()
    # Today's translation window already launched, so only a resume could start it.
    scheduler._SCRIPT_LAST_WINDOW["translate"] = scheduler._SCRIPT_LAST_WINDOW["transcribe"]
    translate_tick()
    assert ("start", "translate") not in plane.calls


def test_a_running_backlog_covers_the_new_translation_window(plane):
    gpu = AsyncMock(return_value={"vendor": "nvidia", "pct": 99, "probe_error": None})
    with patch.object(scheduler, "_sustained_gpu_info", gpu):
        translate_tick()
    assert plane.calls == []  # no second launch
    gpu.assert_not_called()  # and no GPU sampling against its own load
    assert "translate" in scheduler._SCRIPT_LAST_WINDOW


def test_a_stale_pause_resumes_even_if_its_pauser_never_ran(plane):
    scheduler._record_pause({"for": "recommendations", "at": time.time() - scheduler.PAUSE_MAX_SECONDS - 1})
    plane.translating = False
    translate_tick()
    assert plane.calls == [("start", "translate")]


def job(trigger, status, at):
    return {"triggered_by": trigger, "status": status, "created_at": at}


def test_monthly_retry_is_due_only_after_unsuccessful_attempts():
    assert scheduler._monthly_retry_due([job("monthly_cron", "skipped", 1)])
    assert scheduler._monthly_retry_due([job("monthly_cron", "failed", 1), job("monthly_retry", "skipped", 2)])
    assert not scheduler._monthly_retry_due([])
    assert not scheduler._monthly_retry_due([job("api", "skipped", 1)])
    assert not scheduler._monthly_retry_due([job("monthly_cron", "completed", 1)])
    assert not scheduler._monthly_retry_due([job("monthly_cron", "skipped", 1), job("monthly_retry", "pending", 2)])
    # A manual batch that completed since also covers the month.
    assert not scheduler._monthly_retry_due([job("monthly_cron", "skipped", 1), job("api", "completed", 2)])
    # An older month's success does not count.
    assert scheduler._monthly_retry_due([job("api", "completed", 1), job("monthly_cron", "skipped", 2)])
    retries = [job("monthly_retry", "skipped", 2 + i) for i in range(scheduler.MONTHLY_RETRY_LIMIT)]
    assert not scheduler._monthly_retry_due([job("monthly_cron", "skipped", 1), *retries])


def test_monthly_retry_waits_while_transcription_holds_the_lock(plane):
    plane.translating = False
    launcher = MagicMock(return_value="job1")
    with patch.object(recommendation_jobs, "created_since", return_value=[job("monthly_cron", "skipped", 1)]), \
            patch.object(scheduler, "_held_script_lock", return_value="plexmind_media_mutation.lock"), \
            patch.object(scheduler, "_RECOMMENDATION_LAUNCHER", launcher):
        asyncio.run(scheduler._monthly_retry_tick())
    launcher.assert_not_called()
    plane.translating = True
    with patch.object(recommendation_jobs, "created_since", return_value=[job("monthly_cron", "skipped", 1)]), \
            patch.object(scheduler, "_RECOMMENDATION_LAUNCHER", launcher):
        asyncio.run(scheduler._monthly_retry_tick())
    launcher.assert_called_once_with("monthly_retry")
    assert plane.calls == [("stop", "translate")]


def test_reap_now_ignores_the_idle_timeout(tmp_path):
    with patch.object(llama_lifecycle, "ON_DEMAND", True), \
            patch.object(llama_lifecycle, "LOCK_FILE", tmp_path / "llama.lock"), \
            patch.object(llama_lifecycle, "ACTIVITY_FILE", tmp_path / "last_used"), \
            patch.object(llama_lifecycle, "_broker", return_value=("http://broker", {})), \
            patch.object(llama_lifecycle.httpx, "Client") as client:
        (tmp_path / "last_used").write_text("")
        http = client.return_value.__enter__.return_value
        http.get.return_value = MagicMock(status_code=200, json=lambda: {"State": {"Running": True, "Status": "running"}})
        http.post.return_value = MagicMock(status_code=204)
        assert llama_lifecycle.reap_if_idle() is False
        assert llama_lifecycle.reap_if_idle(None, 0) is True

def test_cloud_batch_leaves_translation_running(plane):
    # With a cloud API the batch needs no GPU lock, so a running translation
    # is not stopped to make room for it.
    launcher = MagicMock(return_value="job1")
    with patch.object(llm_client, "CLOUD", True), \
            patch.object(scheduler, "_RECOMMENDATION_LAUNCHER", launcher):
        asyncio.run(scheduler._scheduled_run())
    launcher.assert_called_once_with("monthly_cron")
    assert plane.calls == []
    assert plane.translating is True
    assert "translation_paused" not in scheduler._load_schedule_state()


def test_a_translation_on_the_cloud_api_is_not_paused_for_a_local_batch(plane):
    # The batch on llama.cpp needs the GPU lock; a translation sent to the
    # cloud API does not hold it, so both run.
    plane.translation_on_cloud = True
    launcher = MagicMock(return_value="job1")
    with patch.object(scheduler, "_RECOMMENDATION_LAUNCHER", launcher):
        asyncio.run(scheduler._scheduled_run())
    launcher.assert_called_once_with("monthly_cron")
    assert plane.calls == []
    assert plane.translating is True
    assert "translation_paused" not in scheduler._load_schedule_state()


def test_cloud_monthly_retry_does_not_wait_for_transcription(plane):
    plane.translating = False
    launcher = MagicMock(return_value="job1")
    with patch.object(llm_client, "CLOUD", True), \
            patch.object(recommendation_jobs, "created_since", return_value=[job("monthly_cron", "skipped", 1)]), \
            patch.object(scheduler, "_held_script_lock", return_value="plexmind_media_mutation.lock"), \
            patch.object(scheduler, "_RECOMMENDATION_LAUNCHER", launcher):
        asyncio.run(scheduler._monthly_retry_tick())
    launcher.assert_called_once_with("monthly_retry")
    assert plane.calls == []


# --- Transcription beside a translation that needs no GPU (SIDE_BY_SIDE_JOBS) ---

def test_transcription_starts_beside_a_translation_on_the_agent(plane):
    # The translation holds the library lock shared and no GPU lock: nothing
    # of it is in transcription's way, so it is not stopped.
    plane.translation_on_cloud = True
    transcribe_tick()
    assert plane.calls == [("start", "transcribe")]
    assert plane.translating is True
    assert "translation_paused" not in scheduler._load_schedule_state()
    plane.reap.assert_not_called()


def test_with_the_switch_off_that_translation_is_paused_as_before(plane, monkeypatch):
    monkeypatch.setenv("SIDE_BY_SIDE_JOBS", "0")
    plane.translation_on_cloud = True
    transcribe_tick()
    assert plane.calls == [("stop", "translate"), ("start", "transcribe")]
    assert scheduler._load_schedule_state()["translation_paused"]["for"] == "transcribe"


def test_a_translation_on_the_agent_starts_while_transcription_has_the_gpu(plane):
    plane.translating, plane.transcribing, plane.translation_on_cloud = False, True, True
    gpu = AsyncMock(return_value={"vendor": "nvidia", "pct": 99, "probe_error": None})
    with patch.object(scheduler, "_sustained_gpu_info", gpu):
        translate_tick()
    assert plane.calls == [("start", "translate")]
    gpu.assert_not_called()  # a busy GPU says nothing about a job that does not use it


def test_a_translation_on_the_local_model_waits_for_transcription(plane):
    plane.translating, plane.transcribing = False, True
    translate_tick()
    assert plane.calls == []
    assert "translate" not in scheduler._SCRIPT_LAST_WINDOW


def test_a_paused_local_translation_is_not_resumed_into_a_running_transcription(plane):
    transcribe_tick()                      # pauses the local translation, starts transcription
    plane.transcribing = True
    plane.calls.clear()
    translate_tick()
    assert plane.calls == []               # the GPU is transcription's
    plane.transcribing = False
    translate_tick()
    assert plane.calls == [("start", "translate")]


def maintenance_tick(job="maintenance-audit"):
    schedules = {name: {"enabled": True, "weekday": 0, "hour": 0} for name in scheduler.MAINTENANCE_JOBS}
    with patch.object(scheduler, "job_schedules", return_value=schedules), \
            patch.object(scheduler, "_maintenance_window", side_effect=lambda now, s: "week" if s is schedules[job] else None):
        asyncio.run(scheduler._maintenance_tick())


def test_maintenance_still_pauses_a_translation_that_runs_alone(plane):
    plane.translation_on_cloud = True
    maintenance_tick()
    assert plane.calls == [("stop", "translate"), ("start", "maintenance-audit")]


def test_maintenance_waits_for_transcription_and_leaves_the_translation_beside_it(plane):
    # Maintenance takes the library alone. Stopping the translation would not
    # let it start while transcription runs, so the translation keeps working.
    plane.translation_on_cloud = plane.transcribing = True
    maintenance_tick()
    assert plane.calls == []
    assert "translation_paused" not in scheduler._load_schedule_state()


def test_a_local_batch_does_not_stop_a_translation_that_runs_beside_transcription(plane):
    # The GPU lock is transcription's then; the translation holds none.
    plane.translation_on_cloud = plane.transcribing = True
    launcher = MagicMock(return_value="job1")
    with patch.object(scheduler, "_RECOMMENDATION_LAUNCHER", launcher):
        asyncio.run(scheduler._scheduled_run())
    launcher.assert_called_once_with("monthly_cron")
    assert plane.calls == []
    assert "translation_paused" not in scheduler._load_schedule_state()


def test_the_monthly_retry_waits_while_transcription_runs_beside_a_translation(plane):
    plane.translation_on_cloud = plane.transcribing = True
    launcher = MagicMock(return_value="job1")
    with patch.object(recommendation_jobs, "created_since", return_value=[job("monthly_cron", "skipped", 1)]), \
            patch.object(scheduler, "_RECOMMENDATION_LAUNCHER", launcher):
        asyncio.run(scheduler._monthly_retry_tick())
    launcher.assert_not_called()
    assert plane.calls == []


def test_which_lock_keeps_which_job_out(plane):
    plane.translating = False
    assert scheduler._held_script_lock("transcribe") is None
    plane.translating = plane.translation_on_cloud = True       # a translation on the agent
    assert scheduler._held_script_lock("transcribe") is None
    assert scheduler._held_script_lock("maintenance-audit") == "plexmind_media_mutation.lock"
    assert scheduler._held_script_lock() == "plexmind_media_mutation.lock"
    plane.translation_on_cloud = False                          # the same on the local model
    assert scheduler._held_script_lock("transcribe") == "plexmind_gpu.lock"
    plane.translating, plane.transcribing = False, True         # transcription
    assert scheduler._held_script_lock("translate") == "plexmind_gpu.lock"
    plane.translation_on_cloud = True
    assert scheduler._held_script_lock("translate") is None
    assert scheduler._held_script_lock("retime") == "plexmind_media_mutation.lock"


@pytest.mark.skipif(os.name == "nt", reason="fcntl is a no-op shim on Windows")
def test_real_locks_are_told_apart(tmp_path, monkeypatch):
    monkeypatch.delenv("SIDE_BY_SIDE_JOBS", raising=False)
    library = tmp_path / "plexmind_media_mutation.lock"
    with patch.object(scheduler, "DATA_DIR", tmp_path), \
            patch.object(scheduler, "_translation_needs_gpu", lambda: False):
        assert scheduler._lock_holders("plexmind_media_mutation.lock") is None   # no file yet
        assert not library.exists()                                             # and none made
        with library.open("w") as one, library.open("r") as two:
            scheduler.fcntl.flock(one, scheduler.fcntl.LOCK_SH | scheduler.fcntl.LOCK_NB)
            scheduler.fcntl.flock(two, scheduler.fcntl.LOCK_SH | scheduler.fcntl.LOCK_NB)
            assert scheduler._lock_holders("plexmind_media_mutation.lock") == "shared"
            assert scheduler._held_script_lock("transcribe") is None
            assert scheduler._held_script_lock("translate") is None
            assert scheduler._held_script_lock("maintenance-dupes") == "plexmind_media_mutation.lock"
            monkeypatch.setenv("SIDE_BY_SIDE_JOBS", "0")
            assert scheduler._held_script_lock("transcribe") == "plexmind_media_mutation.lock"
            monkeypatch.delenv("SIDE_BY_SIDE_JOBS")
        with library.open("w") as alone:
            scheduler.fcntl.flock(alone, scheduler.fcntl.LOCK_EX | scheduler.fcntl.LOCK_NB)
            assert scheduler._lock_holders("plexmind_media_mutation.lock") == "alone"
            assert scheduler._held_script_lock("transcribe") == "plexmind_media_mutation.lock"
        assert scheduler._lock_holders("plexmind_media_mutation.lock") is None
