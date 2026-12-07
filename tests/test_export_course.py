import asyncio
import json

import pytest

from canvas_export import state
from canvas_export.collect.courses import exportAllCourses
from canvas_export.state import run
from tests.canvas_fixtures import COURSE, populate_student_course
from tests.fake_canvas import FakeCanvas, json_response


@pytest.fixture
def server():
    fake = FakeCanvas().start()
    yield fake
    fake.stop()


@pytest.fixture
def exporter(tmp_path, server):
    """Start a fresh run pointed at the fake server and a temp output folder."""
    out = tmp_path / "output"
    state.reset(api_url=server.base_url, api_key="token-123", output_dir=str(out), concurrency=4)
    yield out
    state.reset()


def test_exports_a_student_course(server, exporter):
    populate_student_course(server)

    views = asyncio.run(exportAllCourses())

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
    assert (entry["author"], entry["body"]) == ("Test Student", "<p>Hi, I'm new</p>")
    [reply] = entry["topic_replies"]
    assert (reply["author"], reply["body"]) == ("Professor", "<p>Welcome!</p>")
    [reply_to_reply] = reply["topic_replies"]
    assert (reply_to_reply["author"], reply_to_reply["body"]) == ("Test Student", "<p>Thanks!</p>")

    assert [(p["id"], p["title"]) for p in data["pages"]] == [(41, "Syllabus")]
    assert [m["name"] for m in data["modules"]] == ["Week 1"]
    assert [i["title"] for i in data["modules"][0]["items"]] == ["Slides", "Syllabus"]

    assert (course_dir / "course files" / "Week 1" / "slides.pdf").read_bytes() == b"slides-bytes"
    assert (course_dir / "modules" / "Week 1" / "files" / "slides.pdf").read_bytes() == b"slides-bytes"
    assert (course_dir / "assignments" / "Essay 1" / "900_essay.docx").read_bytes() == b"essay-bytes"

    assert run.stats.error_count == 0


def test_student_only_filter_is_sent_to_canvas_by_default(server, exporter):
    populate_student_course(server)

    asyncio.run(exportAllCourses())

    requests = server.requests_for("/api/v1/courses")
    assert requests and all(r["query"]["enrollment_type"] == ["student"] for r in requests)


def test_all_enrollments_when_filter_is_off(server, exporter):
    populate_student_course(server)

    asyncio.run(exportAllCourses(student_enrollments_only=False))

    assert all("enrollment_type" not in r["query"] for r in server.requests_for("/api/v1/courses"))


def test_sections_with_the_same_code_get_separate_folders(server, exporter):
    populate_student_course(server)
    other_section = {**COURSE, "id": 102, "name": "Intro to Computer Science (Section 2)"}
    server.add_handler(
        "/api/v1/courses",
        lambda q: json_response([COURSE, other_section] if q.get("enrollment_state") == ["active"] else []),
    )

    asyncio.run(exportAllCourses())

    term_dir = exporter / "Fall 2025"
    assert sorted(p.name for p in term_dir.iterdir()) == ["CS 101 (101)", "CS 101 (102)"]
    first = json.loads((term_dir / "CS 101 (101)" / "CS 101.json").read_text(encoding="utf-8"))
    second = json.loads((term_dir / "CS 101 (102)" / "CS 101.json").read_text(encoding="utf-8"))
    assert (first["course_id"], second["course_id"]) == (101, 102)
    assert (term_dir / "CS 101 (101)" / "course files" / "Week 1" / "slides.pdf").exists()


def test_prints_progress_as_courses_finish(server, exporter, capsys):
    populate_student_course(server)

    asyncio.run(exportAllCourses())

    assert "[1 of 1 courses finished]" in capsys.readouterr().out


def test_courses_to_skip_are_not_exported(server, exporter):
    populate_student_course(server)
    run.courses_to_skip = [101]

    views = asyncio.run(exportAllCourses())

    assert views == []
    assert server.requests_for("/api/v1/courses/101/assignments") == []
