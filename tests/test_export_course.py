import asyncio
import json
from types import SimpleNamespace

import pytest

import export
from tests.canvas_fixtures import populate_student_course
from tests.fake_canvas import FakeCanvas


@pytest.fixture
def server():
    fake = FakeCanvas().start()
    yield fake
    fake.stop()


@pytest.fixture
def exporter(monkeypatch, tmp_path, server):
    """Point the exporter's module-level settings at the fake server and a temp output folder."""
    out = tmp_path / "output"
    monkeypatch.setattr(export, "args", SimpleNamespace(verbose=False, concurrency=4, singlefile=False), raising=False)
    monkeypatch.setattr(export, "API_URL", server.base_url)
    monkeypatch.setattr(export, "API_KEY", "token-123")
    monkeypatch.setattr(export, "COOKIES_PATH", "")
    monkeypatch.setattr(export, "USER_ID", 0)
    monkeypatch.setattr(export, "COURSES_TO_SKIP", [])
    monkeypatch.setattr(export, "DL_LOCATION", str(out))
    monkeypatch.setattr(export, "extraction_stats", export.ExtractionStats())
    monkeypatch.setattr(export, "_claimed_paths", set())
    monkeypatch.setattr(export, "own_submission_note_shown", False)
    return out


def test_exports_a_student_course(server, exporter):
    populate_student_course(server)

    views = asyncio.run(export.exportAllCourses())

    assert len(views) == 1
    course_dir = exporter / "Fall 2025" / "CS 101"
    data = json.loads((course_dir / "CS 101.json").read_text(encoding="utf-8"))

    assert data["term"] == "Fall 2025"
    assert data["course_code"] == "CS 101"

    [assignment] = data["assignments"]
    assert assignment["title"] == "Essay 1"
    [submission] = assignment["submissions"]
    assert (submission["grade"], submission["raw_score"], submission["user_id"]) == ("A", "9.5", "7")
    assert submission["attachments"][0]["filename"] == "essay.docx"

    assert [a["title"] for a in data["announcements"]] == ["Welcome"]
    [discussion] = data["discussions"]
    [entry] = discussion["topic_entries"]
    assert entry["body"] == "<p>Hi, I'm new</p>"
    assert entry["topic_replies"][0]["body"] == "<p>Welcome!</p>"

    assert [(p["id"], p["title"]) for p in data["pages"]] == [(41, "Syllabus")]
    assert [m["name"] for m in data["modules"]] == ["Week 1"]
    assert [i["title"] for i in data["modules"][0]["items"]] == ["Slides", "Syllabus"]

    assert (course_dir / "course files" / "Week 1" / "slides.pdf").read_bytes() == b"slides-bytes"
    assert (course_dir / "modules" / "Week 1" / "files" / "slides.pdf").read_bytes() == b"slides-bytes"
    assert (course_dir / "assignments" / "Essay 1" / "900_essay.docx").read_bytes() == b"essay-bytes"

    assert export.extraction_stats.error_count == 0


def test_student_only_filter_is_sent_to_canvas(server, exporter):
    populate_student_course(server)

    asyncio.run(export.exportAllCourses(student_enrollments_only=True))

    for request in server.requests_for("/api/v1/courses"):
        assert request["query"]["enrollment_type"] == ["student"]


def test_courses_to_skip_are_not_exported(server, exporter, monkeypatch):
    populate_student_course(server)
    monkeypatch.setattr(export, "COURSES_TO_SKIP", [101])

    views = asyncio.run(export.exportAllCourses())

    assert views == []
    assert server.requests_for("/api/v1/courses/101/assignments") == []
