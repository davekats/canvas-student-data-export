import builtins
import os
import sys

import pytest

from canvas_export import cli, state
from tests.canvas_fixtures import populate_student_course
from tests.fake_canvas import FakeCanvas


@pytest.fixture
def server():
    fake = FakeCanvas().start()
    yield fake
    fake.stop()


@pytest.fixture
def credentials(tmp_path, server):
    path = tmp_path / "credentials.yml"
    path.write_text(f'API_URL: "{server.base_url}/api/v1/"\nAPI_KEY: "secret-token-123"\n', encoding="utf-8")
    return path


def run_cli(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["canvas-export", *args])
    try:
        cli.main()
    finally:
        state.reset()


def test_diagnose_reports_without_writing_or_leaking(monkeypatch, capsys, tmp_path, server, credentials):
    populate_student_course(server)
    output = tmp_path / "output"

    run_cli(monkeypatch, "--config", str(credentials), "--output", str(output), "--diagnose")

    report = capsys.readouterr().out
    assert "Warning: API_URL should not end in /api/v1" in report
    assert "Login check: OK" in report
    assert "Courses: 1 active, 0 completed, 0 skipped" in report
    assert "Courses with a term name: 1 of 1" in report
    assert "  assignments: HTTP 200, 1 item" in report
    assert "  files: HTTP 200, 1 item" in report
    assert "Your own files (--user-files): HTTP 404" in report
    for private in ("secret-token-123", "Test Student", "Intro to Computer Science", "CS 101"):
        assert private not in report
    assert not output.exists()
    # Only reads: every request was a GET to the API
    assert all(r["path"].startswith("/api/v1/") for r in server.requests)


def test_diagnose_reports_a_failed_login(monkeypatch, capsys, server, credentials):
    run_cli(monkeypatch, "--config", str(credentials), "--diagnose")

    report = capsys.readouterr().out
    assert "Login check: FAILED. " in report
    assert "yourschool.instructure.com" in report


@pytest.fixture
def no_export(monkeypatch):
    """Skip the export and snapshots so only the command-line handling runs."""

    async def export(student_enrollments_only):
        os.makedirs(state.run.output_dir)
        return []

    monkeypatch.setattr(cli, "exportAllCourses", export)
    monkeypatch.setattr(cli, "downloadCourseHTML", lambda *args, **kwargs: 0)


@pytest.fixture
def prompts(monkeypatch):
    asked = []
    monkeypatch.setattr(builtins, "input", lambda prompt="": asked.append(prompt))
    return asked


def with_cookies(credentials, tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    with open(credentials, "a", encoding="utf-8") as f:
        f.write(f'COOKIES_PATH: "{cookies.as_posix()}"\n')


class Terminal:
    def isatty(self):
        return True


def test_singlefile_asks_before_starting_in_a_terminal(monkeypatch, tmp_path, credentials, no_export, prompts):
    with_cookies(credentials, tmp_path)
    monkeypatch.setattr(sys, "stdin", Terminal())

    run_cli(monkeypatch, "--config", str(credentials), "--output", str(tmp_path / "out"), "--singlefile")

    assert prompts == ["Press Enter to continue..."]


def test_yes_skips_the_question(monkeypatch, tmp_path, credentials, no_export, prompts):
    with_cookies(credentials, tmp_path)
    monkeypatch.setattr(sys, "stdin", Terminal())

    run_cli(monkeypatch, "--config", str(credentials), "--output", str(tmp_path / "out"), "--singlefile", "--yes")

    assert prompts == []


def test_no_question_without_a_terminal(monkeypatch, tmp_path, credentials, no_export, prompts):
    # Scheduled runs and pipes have nobody to press Enter.
    with_cookies(credentials, tmp_path)

    run_cli(monkeypatch, "--config", str(credentials), "--output", str(tmp_path / "out"), "--singlefile")

    assert prompts == []
