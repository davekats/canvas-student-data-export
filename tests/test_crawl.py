import asyncio
import json

import pytest

from canvas_export import state
from canvas_export.collect.courses import exportAllCourses
from canvas_export.crawl import findLinks
from canvas_export.state import run
from tests.canvas_fixtures import populate_student_course
from tests.fake_canvas import FakeCanvas, Response

API = "/api/v1/courses/101"
HOST = "school.instructure.com"


# -- finding links -----------------------------------------------------------


def test_finds_course_files_pages_and_other_files():
    html = f"""
        <a href="/courses/101/files/61/download?wrap=1">Slides</a>
        <img src="https://{HOST}/courses/101/files/62/preview">
        <a href="https://{HOST}/files/63/download?verifier=abc">Shared file</a>
        <a href="/users/7/files/64">My file</a>
        <a href="/courses/101/pages/art-gallery">Gallery</a>
        <a href="/courses/101/wiki/old%20style">Old link</a>
        <a data-api-endpoint="https://{HOST}/api/v1/courses/202/pages/other-course" href="#">Other course</a>
    """

    files, pages = findLinks(html, HOST)

    assert files == {61: 101, 62: 101, 63: None, 64: None}
    assert pages == {(101, "art-gallery"), (101, "old style"), (202, "other-course")}


def test_ignores_other_sites_and_non_content_links():
    html = """
        <a href="https://example.com/courses/101/files/61">Another site</a>
        <a href="mailto:prof@example.com">Email</a>
        <a href="/courses/101/files">Files list</a>
        <a href="/courses/101/pages">Pages list</a>
        <a href="#top">Top</a>
    """

    assert findLinks(html, HOST) == ({}, set())


def test_a_course_link_wins_over_a_plain_file_link():
    html = '<a href="/files/61">a</a><a href="/courses/101/files/61">b</a><a href="/files/61/download">c</a>'

    assert findLinks(html, HOST)[0] == {61: 101}


# -- following links during an export -----------------------------------------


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


def page(page_id, url, title, body):
    return {"page_id": page_id, "url": url, "title": title, "body": body}


def populate_gallery_course(server):
    """#44: the Pages list is hidden, and the artwork pages are only linked from a gallery page in a module."""
    populate_student_course(server)
    base = server.base_url
    server.add(f"{API}/pages", Response(401, '{"status":"unauthorized"}'))
    server.add_list(
        f"{API}/modules/51/items",
        [{"id": 513, "title": "Art Gallery", "type": "Page", "page_url": "art-gallery"}],
    )
    server.add_json(
        f"{API}/pages/art-gallery",
        page(
            42,
            "art-gallery",
            "Art Gallery",
            '<a href="/courses/101/pages/artwork-1">One</a> <a href="/courses/101/pages/artwork-2">Two</a>'
            '<a href="/courses/101/pages/draft">Unpublished</a> <a href="/courses/202/pages/elsewhere">x</a>',
        ),
    )
    server.add_json(
        f"{API}/pages/artwork-1",
        page(
            43,
            "artwork-1",
            "Artwork 1",
            f'<img src="{base}/courses/101/files/80/preview">'
            '<a href="/courses/101/pages/art-gallery">Back to the gallery</a>',
        ),
    )
    server.add_json(
        f"{API}/pages/artwork-2",
        page(44, "artwork-2", "Artwork 2", '<a href="/courses/101/files/81/download">Notes</a>'),
    )
    server.add(f"{API}/pages/draft", Response(404, '{"errors":[]}'))
    for file_id, name in ((80, "artwork.jpg"), (81, "notes.pdf")):
        server.add_json(
            f"{API}/files/{file_id}",
            {"id": file_id, "display_name": name, "url": f"{base}/files/{file_id}/download?verifier=x"},
        )
        server.add_file(f"/files/{file_id}/download", f"{name}-bytes".encode())


def exported(exporter):
    return json.loads((exporter / "Fall 2025" / "CS 101" / "CS 101.json").read_text(encoding="utf-8"))


def test_follows_links_to_pages_and_files_canvas_doesnt_list(server, exporter):
    populate_gallery_course(server)

    asyncio.run(exportAllCourses())

    pages = exported(exporter)["pages"]
    assert sorted((p["url"], p["title"]) for p in pages) == [
        ("art-gallery", "Art Gallery"),
        ("artwork-1", "Artwork 1"),
        ("artwork-2", "Artwork 2"),
    ]
    assert len(server.requests_for(f"{API}/pages/art-gallery")) == 1  # the link back isn't followed again
    assert server.requests_for("/api/v1/courses/202/pages/elsewhere") == []  # other courses export themselves
    linked = exporter / "Fall 2025" / "CS 101" / "linked files"
    assert (linked / "artwork.jpg").read_bytes() == b"artwork.jpg-bytes"
    assert (linked / "notes.pdf").read_bytes() == b"notes.pdf-bytes"
    assert (run.stats.linked_pages_found, run.stats.linked_files_downloaded) == (3, 2)
    assert run.stats.error_count == 0


def test_files_already_in_the_export_are_not_downloaded_again(server, exporter):
    populate_student_course(server)
    # The assignment links to the slides, which are already saved from the course files.
    server.add_list(
        f"{API}/assignments",
        [{"id": 11, "course_id": 101, "name": "Essay 1", "description": '<a href="/courses/101/files/61">Slides</a>'}],
    )

    asyncio.run(exportAllCourses())

    assert not (exporter / "Fall 2025" / "CS 101" / "linked files").exists()
    assert run.stats.linked_files_downloaded == 0


def test_linked_files_with_the_same_name_get_their_id_added(server, exporter):
    populate_student_course(server)
    base = server.base_url
    server.add_list(
        f"{API}/assignments",
        [
            {
                "id": 11,
                "course_id": 101,
                "name": "Essay 1",
                "description": '<a href="/files/91">a</a><a href="/files/90">b</a>',
            }
        ],
    )
    for file_id in (90, 91):
        server.add_json(
            f"/api/v1/files/{file_id}",
            {"id": file_id, "display_name": "Rubric.pdf", "url": f"{base}/files/{file_id}/download"},
        )
        server.add_file(f"/files/{file_id}/download", f"rubric-{file_id}".encode())

    asyncio.run(exportAllCourses())

    linked = exporter / "Fall 2025" / "CS 101" / "linked files"
    assert (linked / "Rubric.pdf").read_bytes() == b"rubric-90"
    assert (linked / "91_Rubric.pdf").read_bytes() == b"rubric-91"


def test_locked_linked_file_is_skipped(server, exporter):
    populate_student_course(server)
    server.add_list(
        f"{API}/assignments",
        [{"id": 11, "course_id": 101, "name": "Essay 1", "description": '<a href="/courses/101/files/95">Key</a>'}],
    )
    server.add_json(f"{API}/files/95", {"id": 95, "display_name": "answer key.pdf", "locked_for_user": True})

    asyncio.run(exportAllCourses())

    assert run.stats.linked_files_downloaded == 0
    assert run.stats.error_count == 0


# -- skip flags ----------------------------------------------------------------


def test_skip_linked_follows_no_links(server, exporter):
    populate_gallery_course(server)
    run.skip_linked = True

    asyncio.run(exportAllCourses())

    assert exported(exporter)["pages"] == []
    assert server.requests_for(f"{API}/pages/art-gallery") == []
    assert not (exporter / "Fall 2025" / "CS 101" / "linked files").exists()


def test_skip_files_downloads_nothing(server, exporter):
    populate_gallery_course(server)
    run.skip_files = True

    asyncio.run(exportAllCourses())

    downloads = [r for r in server.requests if not r["path"].startswith("/api/")]
    assert downloads == []
    assert len(exported(exporter)["pages"]) == 3  # linked pages are still exported
    files = [p for p in (exporter / "Fall 2025" / "CS 101").rglob("*") if p.is_file()]
    assert [p.name for p in files] == ["CS 101.json"]


def test_skip_submissions_requests_no_submissions(server, exporter):
    populate_student_course(server)
    run.skip_submissions = True

    asyncio.run(exportAllCourses())

    [assignment] = exported(exporter)["assignments"]
    assert assignment["submissions"] == []
    assert not any("/submissions" in r["path"] for r in server.requests)
    assert not any(r["path"] == "/files/900/download" for r in server.requests)
