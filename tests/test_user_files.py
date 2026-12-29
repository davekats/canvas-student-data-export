import asyncio
import sys

import pytest

from canvas_export import cli, state
from canvas_export.collect.courses import exportAllCourses
from canvas_export.state import run
from tests.canvas_fixtures import populate_student_course
from tests.fake_canvas import FakeCanvas, Response


@pytest.fixture
def server():
    fake = FakeCanvas().start()
    yield fake
    fake.stop()


@pytest.fixture
def exporter(tmp_path, server):
    out = tmp_path / "output"
    state.reset(api_url=server.base_url, api_key="token-123", output_dir=str(out), concurrency=4, user_files=True)
    yield out
    state.reset()


def populate_user_files(server):
    base = server.base_url
    server.add_list(
        "/api/v1/users/self/folders",
        [
            {"id": 1, "full_name": "my files"},
            {"id": 2, "full_name": "my files/Submissions/Old Course"},
        ],
    )
    server.add_list(
        "/api/v1/users/self/files",
        [
            {"id": 701, "display_name": "resume.pdf", "folder_id": 1, "url": f"{base}/files/701/download"},
            {"id": 702, "display_name": "final essay.docx", "folder_id": 2, "url": f"{base}/files/702/download"},
            {"id": 703, "display_name": "locked.pdf", "folder_id": 1, "locked_for_user": True},
        ],
    )
    server.add_file("/files/701/download", b"resume-bytes")
    server.add_file("/files/702/download", b"essay-bytes")


def test_downloads_your_own_files_keeping_their_folders(server, exporter):
    populate_student_course(server)
    populate_user_files(server)

    asyncio.run(exportAllCourses())

    my_files = exporter / "My Files"
    assert (my_files / "resume.pdf").read_bytes() == b"resume-bytes"
    assert (my_files / "Submissions" / "Old Course" / "final essay.docx").read_bytes() == b"essay-bytes"
    assert not (my_files / "locked.pdf").exists()
    assert run.stats.user_files_downloaded == 2
    assert run.stats.error_count == 0


def test_not_requested_by_default(server, exporter):
    populate_student_course(server)
    populate_user_files(server)
    run.user_files = False

    asyncio.run(exportAllCourses())

    assert server.requests_for("/api/v1/users/self/files") == []


def test_school_that_blocks_listing_your_files_is_a_note(server, exporter, capsys):
    populate_student_course(server)
    server.add("/api/v1/users/self/files", Response(401, '{"status":"unauthorized"}'))
    server.add_list("/api/v1/users/self/folders", [])

    asyncio.run(exportAllCourses())

    assert "doesn't let you list your own files" in capsys.readouterr().out
    assert run.stats.error_count == 0


def test_user_files_and_skip_files_conflict(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["canvas-export", "--user-files", "--skip-files"])

    with pytest.raises(SystemExit):
        cli.main()

    assert "can't be used together" in capsys.readouterr().err
