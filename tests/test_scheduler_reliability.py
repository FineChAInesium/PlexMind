"""Scheduler fixes from the December audit: jobs must not stop silently."""
import asyncio
import fcntl
import json
import os
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

from app import llama_lifecycle, scheduler


@contextmanager
def isolated(tmp_path, status=None, gpu_pct=5):
    calls = []

    async def launcher(job, max_runtime=0):
        calls.append((job, max_runtime))
        return {"status": "started"}

    async def job_status(job):
        return dict(status or {"running": False, "last_status": "never_run"})

    with patch.object(scheduler, "_SCRIPT_LAUNCHER", launcher), \
            patch.object(scheduler, "_SCRIPT_STATUS", job_status), \
            patch.object(scheduler, "_SCRIPT_STOPPER", AsyncMock()), \
            patch.object(scheduler, "DATA_DIR", tmp_path), \
            patch.object(scheduler, "SENTINEL_PATH", str(tmp_path / "plexmind.running")), \
            patch.object(scheduler, "SCHEDULE_STATE_PATH", tmp_path / "scheduler_state.json"), \
            patch.object(scheduler, "SCHEDULES_PATH", tmp_path / "job_schedules.json"), \
            patch.object(scheduler, "_SCRIPT_LAST_WINDOW", {}), \
            patch.object(scheduler, "_sustained_gpu_info", AsyncMock(return_value={"pct": gpu_pct, "probe_error": "offline"})), \
            patch.object(scheduler, "_script_window_key", return_value="w1"):
        yield calls


def tick(job="transcribe"):
    asyncio.run(scheduler._script_window_tick(job, job.title()))


def test_a_marker_left_by_a_killed_batch_no_longer_blocks_jobs(tmp_path):
    with isolated(tmp_path) as calls:
        (tmp_path / "plexmind.running").write_text("123")
        tick()
    assert calls == [("transcribe", 0)]
    assert not (tmp_path / "plexmind.running").exists()


@pytest.mark.skipif(os.name != "posix", reason="needs a real flock")
def test_a_marker_from_a_running_batch_still_defers(tmp_path):
    with isolated(tmp_path) as calls:
        (tmp_path / "plexmind.running").write_text("123")
        with open(tmp_path / "plexmind_gpu.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            tick()
    assert calls == []
    assert (tmp_path / "plexmind.running").exists()


def test_no_gpu_reading_while_on_demand_llama_is_stopped_does_not_block(tmp_path):
    with isolated(tmp_path, gpu_pct=None) as calls, \
            patch.object(llama_lifecycle, "ON_DEMAND", True), \
            patch.object(llama_lifecycle, "container_state", AsyncMock(return_value="standby")):
        tick()
    assert calls == [("transcribe", 0)]


def test_no_gpu_reading_otherwise_defers_and_says_why(tmp_path):
    with isolated(tmp_path, gpu_pct=None) as calls, patch.object(llama_lifecycle, "ON_DEMAND", False):
        tick()
        assert calls == []
        assert "GPU cannot be read" in scheduler.alerts()["transcribe"]["message"]


def test_a_run_that_fails_is_launched_again_up_to_three_times(tmp_path):
    failed = {"running": False, "last_status": "failed", "last_returncode": 1, "last_finished_at": 9e12}
    with isolated(tmp_path, status=failed) as calls:
        for _ in range(5):
            tick()
        assert len(calls) == scheduler.LAUNCH_RETRIES
        assert "Gave up for this window" in scheduler.alerts()["transcribe"]["message"]


def test_a_successful_run_is_not_relaunched_and_clears_the_alert(tmp_path):
    ok = {"running": False, "last_status": "completed", "last_returncode": 0, "last_finished_at": 9e12}
    with isolated(tmp_path, status=ok) as calls:
        scheduler._set_alert("transcribe", "Retrying: something")
        tick()
        tick()
        assert len(calls) == 1
        assert "transcribe" not in scheduler.alerts()


def test_saved_max_runtime_reaches_scheduled_runs(tmp_path):
    with isolated(tmp_path) as calls:
        scheduler.save_job_schedule("transcribe", {"max_runtime": 90, "start_hour": 6})
        tick()
        assert calls == [("transcribe", 90)]
        assert scheduler.job_schedules()["transcribe"]["start_hour"] == 6


def test_schedule_validation(tmp_path):
    with isolated(tmp_path):
        with pytest.raises(ValueError):
            scheduler.save_job_schedule("transcribe", {"start_hour": 24})
        with pytest.raises(ValueError):
            scheduler.save_job_schedule("maintenance-audit", {"max_runtime": 5})
        with pytest.raises(ValueError):
            scheduler.save_job_schedule("nope", {})


def test_a_user_stop_inside_the_window_is_final(tmp_path):
    stopped = {"running": False, "last_status": "interrupted", "last_returncode": None, "last_finished_at": 9e12}
    with isolated(tmp_path, status=stopped) as calls, \
            patch.object(scheduler, "_script_window_key", return_value="w1"):
        scheduler.mark_window_done("transcribe")
        tick()
    assert calls == []


def test_maintenance_runs_weekly_at_its_saved_time(tmp_path):
    monday_4am = datetime(2026, 12, 7, 4, 5)
    with isolated(tmp_path) as calls, patch.object(scheduler, "datetime") as dt:
        dt.now.return_value = monday_4am
        asyncio.run(scheduler._maintenance_tick())   # audit is on by default
        asyncio.run(scheduler._maintenance_tick())   # once a week
        assert calls == [("maintenance-audit", 0)]
        scheduler.save_job_schedule("maintenance-dupes", {"enabled": True, "weekday": 0, "hour": 4})
        asyncio.run(scheduler._maintenance_tick())
        assert calls[-1] == ("maintenance-dupes", 0)
        dt.now.return_value = datetime(2026, 12, 8, 4, 5)    # Tuesday: nothing
        asyncio.run(scheduler._maintenance_tick())
        assert len(calls) == 2


def test_the_api_saves_schedules_and_reports_alerts(tmp_path):
    from fastapi.testclient import TestClient
    from app import main
    with isolated(tmp_path), patch.object(main, "_API_KEY", "k"), \
            patch("app.scheduler.gpu_info", return_value={"pct": 1, "vendor": "nvidia"}):
        client = TestClient(main.app)
        saved = client.post("/api/scheduler/jobs/maintenance-pgs", json={"enabled": True, "hour": 2},
                            headers={"X-API-Key": "k"})
        assert saved.status_code == 200 and saved.json()["schedules"]["maintenance-pgs"]["enabled"] is True
        assert client.post("/api/scheduler/jobs/transcribe", json={"start_hour": 30},
                           headers={"X-API-Key": "k"}).status_code == 422
        scheduler._set_alert("translate", "Did not start: x")
        status = client.get("/api/scheduler/status", headers={"X-API-Key": "k"}).json()
        assert status["alerts"]["translate"]["message"] == "Did not start: x"
        assert status["schedules"]["maintenance-pgs"]["hour"] == 2
