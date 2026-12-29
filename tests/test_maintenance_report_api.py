"""GET /api/maintenance/report: the newest audit or report, as the dashboard's
Maintenance page shows it. The jobs write the reports as root and the dashboard
is another user, so a report it may not read has to be told apart from a fault.
"""
import os
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import main

KEY = "test-api-key"
HEADERS = {"X-API-Key": KEY}
URL = "/api/maintenance/report"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("REPORT_DIR", raising=False)
    with patch.object(main, "_API_KEY", KEY), patch.dict(main._SESSIONS, clear=True):
        yield TestClient(main.app)


def write(folder, name, text, mtime):
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def test_the_report_needs_the_api_key(client):
    assert client.get(URL).status_code == 403


def test_no_reports_yet_is_an_empty_answer_not_an_error(client, tmp_path):
    empty = {"name": None, "text": "", "updated": None, "truncated": False}
    assert client.get(URL, headers=HEADERS).json() == empty      # no folder
    (tmp_path / "reports").mkdir()
    write(tmp_path / "reports", "notes.log", "not a report", 500)
    assert client.get(URL, headers=HEADERS).json() == empty      # nothing of ours in it


def test_the_newest_audit_comes_before_a_later_report(client, tmp_path):
    reports = tmp_path / "reports"
    write(reports, "audit_2026-01-01_000000.txt", "old audit", 100)
    write(reports, "audit_2026-01-02_000000.txt", "LIBRARY AUDIT REPORT", 200)
    write(reports, "report_2026-01-03.md", "# Pipeline Dashboard Report", 300)
    answer = client.get(URL, headers=HEADERS)
    assert answer.status_code == 200
    assert answer.json() == {"name": "audit_2026-01-02_000000.txt", "text": "LIBRARY AUDIT REPORT",
                             "updated": 200.0, "truncated": False}


def test_a_report_set_by_its_own_folder_and_a_long_one(client, tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere"
    write(elsewhere, "report_2026-01-03.md", "x" * 200_001, 300)
    monkeypatch.setenv("REPORT_DIR", str(elsewhere))
    answer = client.get(URL, headers=HEADERS).json()
    assert (answer["name"], len(answer["text"]), answer["truncated"]) == ("report_2026-01-03.md", 200_000, True)


def test_a_report_the_dashboard_may_not_read_says_what_to_do(client, tmp_path):
    write(tmp_path / "reports", "audit_2026-01-02_000000.txt", "LIBRARY AUDIT REPORT", 200)
    with patch.object(main.Path, "read_bytes", side_effect=PermissionError(13, "Permission denied")):
        answer = client.get(URL, headers=HEADERS)
    assert answer.status_code == 503
    assert "not allowed to read" in answer.json()["detail"]
    assert "Audit Library" in answer.json()["detail"]


def test_any_other_fault_while_reading_is_a_503_too(client, tmp_path):
    write(tmp_path / "reports", "audit_2026-01-02_000000.txt", "LIBRARY AUDIT REPORT", 200)
    with patch.object(main.Path, "read_bytes", side_effect=OSError(5, "Input/output error")):
        answer = client.get(URL, headers=HEADERS)
    assert (answer.status_code, answer.json()["detail"]) == (503, "Could not read the maintenance reports")


def test_a_report_that_goes_away_while_it_is_read_is_a_503_not_a_crash(client, tmp_path):
    """Its time used to be asked for after the try: a report removed in between
    (the log clean-up, a backup restoring the folder) was an unhandled error."""
    report = write(tmp_path / "reports", "audit_2026-01-02_000000.txt", "LIBRARY AUDIT REPORT", 200)
    read = main.Path.read_bytes

    def read_then_remove(path):
        data = read(path)
        report.unlink()
        return data

    with patch.object(main.Path, "read_bytes", read_then_remove):
        answer = client.get(URL, headers=HEADERS)
    assert answer.status_code == 503
