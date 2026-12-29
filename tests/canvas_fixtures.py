"""Canned Canvas data for a student with one course, served by FakeCanvas.

Shapes follow the Canvas REST API documentation (developerdocs.instructure.com).
"""

from tests.fake_canvas import json_response

STUDENT = {"id": 7, "name": "Test Student"}

COURSE = {
    "id": 101,
    "name": "Intro to Computer Science",
    "course_code": "CS 101",
    "term": {"id": 1, "name": "Fall 2025"},
}


def populate_student_course(server):
    """Register every route the exporter calls for one student course. Returns the course dict."""
    base = server.base_url
    api = "/api/v1/courses/101"

    server.add_json("/api/v1/users/self", STUDENT)
    server.add_handler(
        "/api/v1/courses",
        lambda q: json_response([COURSE] if q.get("enrollment_state") == ["active"] else []),
    )

    # Assignments: the class submissions list is not allowed for a student, so the
    # exporter falls back to submissions/self.
    server.add_list(
        f"{api}/assignments",
        [
            {
                "id": 11,
                "course_id": 101,
                "name": "Essay 1",
                "description": "<p>Write an essay.</p>",
                "created_at": "2025-09-01T12:00:00Z",
                "due_at": "2025-09-08T23:59:00Z",
                "html_url": f"{base}/courses/101/assignments/11",
                "points_possible": 10.0,
                "submissions_download_url": f"{base}/courses/101/assignments/11/submissions?zip=1",
            }
        ],
    )
    server.add_json(f"{api}/assignments/11/submissions", {"status": "unauthorized"}, status=401)
    own_submission = {
        "id": 500,
        "grade": "A",
        "score": 9.5,
        "attempt": 1,
        "user_id": 7,
        "preview_url": f"{base}/courses/101/assignments/11/submissions/7?preview=1",
        "submission_comments": [{"id": 1, "comment": "Nice work"}],
        "attachments": [
            {
                "id": 900,
                "filename": "essay.docx",
                "display_name": "essay.docx",
                "url": f"{base}/files/900/download?download_frd=1&verifier=abc",
            }
        ],
    }
    # Canvas serves a student's own submission at both submissions/self and submissions/:user_id
    server.add_json(f"{api}/assignments/11/submissions/self", own_submission)
    server.add_json(f"{api}/assignments/11/submissions/{STUDENT['id']}", own_submission)
    server.add_file("/files/900/download", b"essay-bytes")

    # Announcements and discussions share the discussion_topics endpoint.
    announcement = {
        "id": 21,
        "title": "Welcome",
        "user_name": "Professor",
        "message": "<p>Hello class</p>",
        "created_at": "2025-08-30T09:00:00Z",
        "html_url": f"{base}/courses/101/discussion_topics/21",
        "discussion_subentry_count": 0,
    }
    discussion = {
        "id": 31,
        "title": "Introductions",
        "user_name": "Professor",
        "message": "<p>Say hi</p>",
        "created_at": "2025-09-02T09:00:00Z",
        "html_url": f"{base}/courses/101/discussion_topics/31",
        "discussion_subentry_count": 2,
    }
    server.add_handler(
        f"{api}/discussion_topics",
        lambda q: json_response([announcement] if q.get("only_announcements") == ["true"] else [discussion]),
    )
    server.add_list(
        f"{api}/discussion_topics/31/entries",
        [
            {
                "id": 301,
                "user_name": "Test Student",
                "message": "<p>Hi, I'm new</p>",
                "created_at": "2025-09-02T10:00:00Z",
            }
        ],
    )
    server.add_list(
        f"{api}/discussion_topics/31/entries/301/replies",
        [
            {
                "id": 302,
                "user_name": "Professor",
                "message": "<p>Welcome!</p>",
                "created_at": "2025-09-02T11:00:00Z",
            }
        ],
    )

    # The whole thread, three levels deep. The entries/replies routes above only reach two.
    server.add_json(
        f"{api}/discussion_topics/31/view",
        {
            "participants": [{"id": 7, "display_name": "Test Student"}, {"id": 2, "display_name": "Professor"}],
            "view": [
                {
                    "id": 301,
                    "user_id": 7,
                    "parent_id": None,
                    "message": "<p>Hi, I'm new</p>",
                    "created_at": "2025-09-02T10:00:00Z",
                    "replies": [
                        {
                            "id": 302,
                            "user_id": 2,
                            "parent_id": 301,
                            "message": "<p>Welcome!</p>",
                            "created_at": "2025-09-02T11:00:00Z",
                            "replies": [
                                {
                                    "id": 303,
                                    "user_id": 7,
                                    "parent_id": 302,
                                    "message": "<p>Thanks!</p>",
                                    "created_at": "2025-09-02T12:00:00Z",
                                }
                            ],
                        }
                    ],
                }
            ],
            "new_entries": [],
        },
    )

    # Pages
    server.add_list(f"{api}/pages", [{"page_id": 41, "url": "syllabus", "title": "Syllabus"}])
    server.add_json(
        f"{api}/pages/syllabus",
        {
            "page_id": 41,
            "url": "syllabus",
            "title": "Syllabus",
            "body": "<p>Course rules</p>",
            "created_at": "2025-08-01T00:00:00Z",
            "updated_at": "2025-08-15T00:00:00Z",
        },
    )

    # Modules: one file item and one page item
    server.add_list(f"{api}/modules", [{"id": 51, "name": "Week 1"}])
    server.add_list(
        f"{api}/modules/51/items",
        [
            {
                "id": 511,
                "title": "Slides",
                "type": "File",
                "content_id": 61,
                "html_url": f"{base}/courses/101/modules/items/511",
            },
            {
                "id": 512,
                "title": "Syllabus",
                "type": "Page",
                "page_url": "syllabus",
                "html_url": f"{base}/courses/101/modules/items/512",
            },
        ],
    )

    # Course files
    slides = {
        "id": 61,
        "display_name": "slides.pdf",
        "folder_id": 71,
        "url": f"{base}/files/61/download?download_frd=1&verifier=def",
    }
    server.add_json(f"{api}/files/61", slides)
    server.add_list(f"{api}/files", [slides])
    server.add_json(f"{api}/folders/71", {"id": 71, "full_name": "course files/Week 1"})
    server.add_file("/files/61/download", b"slides-bytes")

    return COURSE
