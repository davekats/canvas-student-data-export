import asyncio
import sys

import pytest

from canvas_export import cli, state
from canvas_export.collect.courses import exportAllCourses
from canvas_export.config import _parse_extensions, _parse_size
from canvas_export.filters import skipReason
from canvas_export.state import run
from tests.canvas_fixtures import populate_student_course
from tests.fake_canvas import FakeCanvas
from tests.test_crawl import populate_gallery_course
from tests.test_user_files import populate_user_files

MB = 1024**2


@pytest.mark.parametrize(
    "value, size",
    [
        ("100MB", 100 * MB),
        ("1.5 GB", int(1.5 * 1024**3)),
        ("500k", 500 * 1024),
        ("2048", 2048),
        (4096, 4096),
        ("10mib", 10 * MB),
        ("1TB", 1024**4),
    ],
)
def test_sizes_are_parsed(value, size):
    assert _parse_size(value) == size


@pytest.mark.parametrize("value", ["lots", "100 XB", "-5MB", "0", True, "MB"])
def test_bad_sizes_are_rejected(value):
    with pytest.raises(ValueError):
        _parse_size(value)


def test_extensions_are_normalized():
    assert _parse_extensions("mp4, .MOV,,") == {"mp4", "mov"}
    assert _parse_extensions(["mp4", ".M4A"]) == {"mp4", "m4a"}
    assert _parse_extensions(None) == frozenset()


def test_skip_reasons():
    state.reset(max_file_size=100 * MB, skip_extensions=frozenset({"mp4"}))
    try:
        assert skipReason("Lecture 1.MP4", 5) == ".mp4 files are skipped"
        assert skipReason("recording.mov", 250 * MB) == "250 MB is over the 100 MB limit"
        assert skipReason("slides.pdf", 2 * MB) is None
        assert skipReason("unknown size.mov", None) is None
        assert skipReason("README", 10) is None
    finally:
        state.reset()


# -- during an export ------------------------------------------------------------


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


def add_sizes(server):
    """Give every file in the fixtures a size: the recording-like ones are big."""
    base = server.base_url
    big = 300 * MB
    server.add_list(
        "/api/v1/courses/101/files",
        [
            {
                "id": 61,
                "display_name": "slides.pdf",
                "folder_id": 71,
                "size": 2 * MB,
                "url": f"{base}/files/61/download?download_frd=1&verifier=def",
            },
            {
                "id": 66,
                "display_name": "Lecture 1.mp4",
                "folder_id": 71,
                "size": big,
                "url": f"{base}/files/66/download",
            },
            {
                "id": 67,
                "display_name": "Lab walkthrough.mov",
                "folder_id": 71,
                "size": big,
                "url": f"{base}/files/67/download",
            },
        ],
    )
    server.add_json(
        "/api/v1/courses/101/files/80",
        {"id": 80, "display_name": "artwork.jpg", "size": big, "url": f"{base}/files/80/download"},
    )


def test_large_files_and_skipped_extensions_are_not_downloaded(server, exporter):
    populate_gallery_course(server)
    populate_user_files(server)
    add_sizes(server)
    run.max_file_size = 100 * MB
    run.skip_extensions = frozenset({"mp4"})

    asyncio.run(exportAllCourses())

    course = exporter / "Fall 2025" / "CS 101"
    assert (course / "course files" / "Week 1" / "slides.pdf").exists()
    assert not (course / "course files" / "Week 1" / "Lecture 1.mp4").exists()  # extension
    assert not (course / "course files" / "Week 1" / "Lab walkthrough.mov").exists()  # size
    assert not (course / "linked files" / "artwork.jpg").exists()  # size
    assert (course / "linked files" / "notes.pdf").exists()  # no size given, so kept
    downloaded = {r["path"] for r in server.requests if not r["path"].startswith("/api/")}
    assert not downloaded & {"/files/66/download", "/files/67/download", "/files/80/download"}
    assert run.stats.files_skipped == 3
    assert run.stats.error_count == 0


def test_submission_attachments_and_your_files_are_filtered_too(server, exporter):
    populate_student_course(server)
    populate_user_files(server)
    run.skip_extensions = frozenset({"docx"})

    asyncio.run(exportAllCourses())

    assert not (exporter / "Fall 2025" / "CS 101" / "assignments" / "Essay 1").exists()
    assert not (exporter / "My Files" / "Submissions" / "Old Course" / "final essay.docx").exists()
    assert (exporter / "My Files" / "resume.pdf").exists()
    assert run.stats.files_skipped == 2


def run_cli(monkeypatch, tmp_path, config, *args):
    creds = tmp_path / "credentials.yml"
    creds.write_text('API_URL: "https://school.instructure.com"\nAPI_KEY: "t"\n' + config, encoding="utf-8")
    captured = {}

    async def export(student_enrollments_only):
        captured.update(size=run.max_file_size, extensions=run.skip_extensions)
        raise SystemExit(0)

    monkeypatch.setattr(cli, "exportAllCourses", export)
    monkeypatch.setattr(sys, "argv", ["canvas-export", "--config", str(creds), *args])
    try:
        with pytest.raises(SystemExit):
            cli.main()
    finally:
        state.reset()
    return captured


def test_settings_come_from_the_credentials_file(monkeypatch, tmp_path):
    settings = run_cli(monkeypatch, tmp_path, "MAX_FILE_SIZE: 100MB\nSKIP_EXTENSIONS: [mp4, mov]\n")

    assert settings == {"size": 100 * MB, "extensions": {"mp4", "mov"}}


def test_flags_override_the_credentials_file(monkeypatch, tmp_path):
    settings = run_cli(
        monkeypatch,
        tmp_path,
        "MAX_FILE_SIZE: 100MB\nSKIP_EXTENSIONS: [mp4]\n",
        "--max-file-size",
        "1GB",
        "--skip-extensions",
        "m4a",
    )

    assert settings == {"size": 1024**3, "extensions": {"m4a"}}


def test_bad_size_is_an_error(monkeypatch, tmp_path, capsys):
    settings = run_cli(monkeypatch, tmp_path, "", "--max-file-size", "huge")

    assert settings == {}  # stopped before the export
    assert "Error: MAX_FILE_SIZE / --max-file-size: not a file size" in capsys.readouterr().out
