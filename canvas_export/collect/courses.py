"""Exporting whole courses."""

import asyncio
import json
import os
import sys

import jsonpickle

from canvas_export.client import CanvasClient
from canvas_export.collect.assignments import download_submission_attachments, findCourseAssignments
from canvas_export.collect.discussions import findCourseAnnouncements, findCourseDiscussions
from canvas_export.collect.files import downloadCourseFiles
from canvas_export.collect.modules import findCourseModules
from canvas_export.collect.pages import findCoursePages
from canvas_export.paths import makeValidFilename
from canvas_export.reporting import CanvasErrorHandler, _course_log, log
from canvas_export.state import run
from canvas_export.views import courseView


async def _get_courses_to_export(canvas, student_enrollments_only: bool):
    """Return active and completed course lists, optionally limited to student enrollments."""
    course_query = {"include[]": "term"}
    if student_enrollments_only:
        course_query["enrollment_type"] = "student"

    return await asyncio.gather(
        *(canvas.getAll("courses", enrollment_state=state, **course_query) for state in ("active", "completed"))
    )


async def getCourseView(course):
    course_view = courseView()

    # Course ID
    course_view.course_id = course.id if hasattr(course, "id") else 0

    # Course term
    # include[]=term returns the term as a JSON object, e.g. {"id": 1, "name": "Fall 2025"}
    term = getattr(course, "term", None)
    course_view.term = makeValidFilename((term.get("name") or "") if isinstance(term, dict) else "")

    # Course code
    course_view.course_code = makeValidFilename(course.course_code if hasattr(course, "course_code") else "")

    # Course name
    course_view.name = course.name if hasattr(course, "name") else ""

    log(f"Working on: {course_view.term}: {course_view.name}")

    # These only depend on the course, so fetch them all concurrently.
    log("  Getting assignments, announcements, discussions, pages and modules; downloading files")
    (
        course_view.assignments,
        course_view.announcements,
        course_view.discussions,
        course_view.pages,
        course_view.modules,
        _,
    ) = await asyncio.gather(
        findCourseAssignments(course),
        findCourseAnnouncements(course),
        findCourseDiscussions(course),
        findCoursePages(course),
        findCourseModules(course, course_view),
        downloadCourseFiles(course, course_view),
    )
    log(f"    Found {len(course_view.assignments)} assignments")
    log(f"    Found {len(course_view.announcements)} announcements")
    log(f"    Found {len(course_view.discussions)} discussions")
    log(f"    Found {len(course_view.pages)} pages")

    return course_view


async def exportCourse(course):
    """Export one course. Its console output is collected and printed as one block when it finishes."""
    output = []
    _course_log.set(output)  # each course runs in its own task, so this only affects this course
    try:
        course_view = await getCourseView(course)

        log("  Downloading submission attachments")
        await download_submission_attachments(course, course_view)

        log("  Exporting all course data")
        exportAllCourseData(course_view)

        # Show mini-summary for this course
        assignments_count = len(course_view.assignments)
        submissions_count = sum(len(a.submissions) for a in course_view.assignments)
        modules_count = len(course_view.modules)
        pages_count = len(course_view.pages)
        announcements_count = len(course_view.announcements)
        discussions_count = len(course_view.discussions)

        log(f"  ✓ Course data exported:")
        log(f"    • {assignments_count} assignments with {submissions_count} submissions (JSON)")
        log(f"    • {modules_count} modules (JSON)")
        log(f"    • {pages_count} pages (JSON)")
        log(f"    • {announcements_count} announcements (JSON)")
        log(f"    • {discussions_count} discussions (JSON)")
        return course_view
    finally:
        print("\n".join(output) + "\n")


def exportAllCourseData(course_view):
    json_str = json.dumps(json.loads(jsonpickle.encode(course_view, unpicklable=False)), indent=4)

    course_output_dir = os.path.join(run.output_dir, course_view.term, course_view.course_code)

    # Create directory if not present
    if not os.path.exists(course_output_dir):
        os.makedirs(course_output_dir)

    course_output_path = os.path.join(course_output_dir, course_view.course_code + ".json")

    log(f"    Exporting JSON data for {course_view.course_code}...")
    with open(course_output_path, "w") as out_file:
        out_file.write(json_str)

    run.stats.json_files_created += 1
    log(f"      ✓ Data saved to: {course_output_path}")


async def exportAllCourses(student_enrollments_only=False):
    """Check the credentials, then export every course concurrently. Returns course views in course-list order."""

    auth_description = "API key" if run.api_key else f"browser cookies from {run.cookies_path}"
    print(f"\nConnecting to Canvas using {auth_description}…\n")

    async with CanvasClient(run.api_url, run.concurrency, api_key=run.api_key, cookies_path=run.cookies_path) as client:
        run.client = client
        # Test the connection and credentials
        try:
            user = await run.client.get("users/self")
            print(f"Successfully authenticated as: {user.name} (ID: {user.id})")
            if run.user_id and user.id != run.user_id:
                print(f"Warning: Authenticated user ID ({user.id}) does not match configured USER_ID ({run.user_id})")
            run.user_id = user.id
        except Exception as e:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "Canvas authentication")
            if CanvasErrorHandler.is_fatal_error(error_type):
                print(f"FATAL: {message}")
                sys.exit(1)
            else:
                CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)

        print(f"Creating output directory: {run.output_dir}\n")
        os.makedirs(run.output_dir, exist_ok=True)

        print("Getting list of all courses\n")
        if student_enrollments_only:
            print("  Filtering to courses with a student enrollment\n")
        courses_list = await _get_courses_to_export(run.client, student_enrollments_only)

        skip = set(run.courses_to_skip)
        courses = [
            course
            for courses in courses_list
            for course in courses
            if not (course.id in skip or not hasattr(course, "name") or not hasattr(course, "term"))
        ]

        print(f"Exporting {len(courses)} courses concurrently (at most {run.concurrency} Canvas requests in flight)\n")
        return await asyncio.gather(*(exportCourse(course) for course in courses))
