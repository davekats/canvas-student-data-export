import asyncio
import json

import pytest

from canvas_export import state
from canvas_export.collect.courses import exportAllCourses
from canvas_export.collect.discussions import _mergeNewEntries
from canvas_export.state import run
from tests.canvas_fixtures import populate_student_course
from tests.fake_canvas import FakeCanvas, Response

VIEW = "/api/v1/courses/101/discussion_topics/31/view"


@pytest.fixture
def server():
    fake = FakeCanvas().start()
    yield fake
    fake.stop()


@pytest.fixture
def exporter(tmp_path, server):
    out = tmp_path / "output"
    state.reset(api_url=server.base_url, api_key="token-123", output_dir=str(out), concurrency=4)
    yield out
    state.reset()


def exported_discussion(exporter):
    data = json.loads((exporter / "Fall 2025" / "CS 101" / "CS 101.json").read_text(encoding="utf-8"))
    [discussion] = data["discussions"]
    return discussion


def test_falls_back_to_two_levels_when_view_is_unavailable(server, exporter):
    populate_student_course(server)
    server.add(VIEW, Response(404, '{"errors":[]}'))

    asyncio.run(exportAllCourses())

    [entry] = exported_discussion(exporter)["topic_entries"]
    assert entry["body"] == "<p>Hi, I'm new</p>"
    assert [r["body"] for r in entry["topic_replies"]] == ["<p>Welcome!</p>"]
    assert run.stats.error_count == 0


def test_post_first_discussion_is_a_note_not_an_error(server, exporter, capsys):
    populate_student_course(server)
    server.add(VIEW, Response(403, "require_initial_post"))

    asyncio.run(exportAllCourses())

    assert exported_discussion(exporter)["topic_entries"] == []
    assert "only visible after you post" in capsys.readouterr().out
    assert run.stats.error_count == 0
    assert server.requests_for("/api/v1/courses/101/discussion_topics/31/entries") == []


def test_new_entries_are_placed_under_their_parents():
    entries = [{"id": 1, "parent_id": None, "replies": [{"id": 2, "parent_id": 1}]}]
    new_entries = [
        {"id": 5, "parent_id": 4},
        {"id": 4, "parent_id": 2},
        {"id": 3, "parent_id": None},
        {"id": 2, "parent_id": 1},  # already in the cached view
    ]

    _mergeNewEntries(entries, new_entries)

    assert [e["id"] for e in entries] == [1, 3]
    [reply] = entries[0]["replies"]
    assert reply["replies"][0]["id"] == 4
    assert reply["replies"][0]["replies"][0]["id"] == 5
