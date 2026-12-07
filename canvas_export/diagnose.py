"""--diagnose: read-only checks of the setup, printed as a report that is safe to paste into an issue."""

import os
import platform
import shutil
import subprocess
import sys

import httpx

from canvas_export import __version__, singlefile
from canvas_export.client import CanvasException
from canvas_export.collect.courses import _get_courses_to_export
from canvas_export.startup import StartupError, checkConnection, openClient
from canvas_export.state import run

# The first page of each list the export reads from a course.
COURSE_ENDPOINTS = [
    ("assignments", "assignments", {}),
    ("announcements", "discussion_topics", {"only_announcements": "true"}),
    ("discussions", "discussion_topics", {}),
    ("pages", "pages", {}),
    ("modules", "modules", {}),
    ("files", "files", {}),
]


def _redact(text):
    """Keep secrets and the user's home folder (which usually contains their name) out of the report."""
    for secret, replacement in ((run.api_key, "<API_KEY>"), (os.path.expanduser("~"), "~")):
        if secret and len(secret) > 1:
            text = text.replace(secret, replacement)
    return text


async def _probe(client, path, **params):
    """Describe how Canvas answers one list endpoint, without its contents."""
    try:
        response = await client.fetch(path, per_page=100, **params)
    except httpx.TransportError as e:
        return f"connection error ({type(e).__name__})"
    status = f"HTTP {response.status_code}"
    if not response.is_success:
        return status
    try:
        items = client.json(response)
    except ValueError:
        return f"{status}, not JSON"
    if not isinstance(items, list):
        return f"{status}, not a list"
    more = "+" if "next" in response.links else ""
    return f"{status}, {len(items)}{more} item{'' if len(items) == 1 and not more else 's'}"


def _toolLines():
    node = shutil.which("node")
    node_version = "not found"
    if node:
        try:
            result = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=15)
            node_version = result.stdout.strip() or "found, version unknown"
        except (OSError, subprocess.SubprocessError):
            node_version = "found, version unknown"
    singlefile_state = "installed" if os.path.exists(singlefile.SINGLEFILE_NODE_ENTRY) else "not installed"
    return [
        f"Node.js: {node_version}",
        f"SingleFile: {singlefile_state}",
        f"Chrome: {singlefile.CHROME_PATH or 'not found'}",
    ]


async def _canvasLines(student_enrollments_only):
    lines = [
        f"Canvas host: {httpx.URL(run.api_url).host}",
        f"Signing in with: {'API key' if run.api_key else 'browser cookies'}",
    ]
    try:
        client = openClient()
    except StartupError as e:
        return lines + [f"Login check: FAILED. {e}"]

    async with client:
        try:
            user, notes = await checkConnection(client)
        except StartupError as e:
            return lines + [f"Login check: FAILED. {e}"]
        lines.append("Login check: OK")
        lines += [f"Warning: {note}" for note in notes]
        if run.user_id and user.id != run.user_id:
            lines.append("Warning: USER_ID in the credentials file doesn't match the logged-in user")

        try:
            active, completed = await _get_courses_to_export(client, student_enrollments_only)
        except (CanvasException, httpx.TransportError) as e:
            return lines + [f"Course list: FAILED ({type(e).__name__}: {e})"]
        skipped = [c for c in active + completed if c.id in run.courses_to_skip]
        lines.append(
            f"Courses: {len(active)} active, {len(completed)} completed, {len(skipped)} skipped by COURSES_TO_SKIP"
            f" (STUDENT_ENROLLMENTS_ONLY: {str(student_enrollments_only).lower()})"
        )
        lines.append(f"Your own files (--user-files): {await _probe(client, 'users/self/files')}")
        courses = [c for c in active + completed if c.id not in run.courses_to_skip]
        terms = sum(1 for c in courses if (getattr(c, "term", None) or {}).get("name"))
        lines.append(f"Courses with a term name: {terms} of {len(courses)}")
        if not courses:
            return lines

        lines.append("First course to export:")
        course = courses[0]
        for label, endpoint, params in COURSE_ENDPOINTS:
            lines.append(f"  {label}: {await _probe(client, f'courses/{course.id}/{endpoint}', **params)}")
    return lines


async def diagnose(student_enrollments_only):
    """Print the report. Reads from Canvas but writes nothing."""
    lines = [
        f"Canvas Student Data Export {__version__}",
        f"Python {platform.python_version()} on {platform.platform()}",
    ]
    lines += await _canvasLines(student_enrollments_only)
    lines += _toolLines()

    print("Diagnostic report. It contains no course names, content or credentials.")
    print("Copy everything between the lines into your issue:\n")
    print("-" * 60)
    print(_redact("\n".join(lines)))
    print("-" * 60)
    sys.stdout.flush()
