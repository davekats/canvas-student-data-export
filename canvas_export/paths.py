"""File and folder naming for the export."""

import os
import re
import string
import unicodedata

from canvas_export.state import run


def claimDownloadPath(path):
    """Return True if the caller should download to path: it is neither on disk nor already claimed."""
    if path in run.claimed_paths or os.path.exists(path):
        return False
    run.claimed_paths.add(path)
    return True


def markFileSaved(course_id, file_id):
    """Record that a course file is in the export, so links to it don't download it again."""
    run.saved_file_ids.setdefault(course_id, set()).add(file_id)


# Max PATH length is 260 characters on Windows. 70 is just an estimate for a reasonable max folder name to prevent the chance of reaching the limit
# Applies to modules, assignments, announcements, and discussions
# If a folder exceeds this limit, a "-" will be added to the end to indicate it was shortened ("..." not valid)
MAX_FOLDER_NAME_SIZE = 70


def makeValidFilename(input_str):
    if not input_str:
        return input_str

    # Normalize Unicode and whitespace
    input_str = unicodedata.normalize("NFKC", input_str)
    input_str = input_str.replace("\u00a0", " ")  # NBSP to space
    input_str = re.sub(r"\s+", " ", input_str)

    # Remove invalid characters
    valid_chars = "-_.() " + string.ascii_letters + string.digits
    input_str = input_str.replace("+", " ")  # Canvas default for spaces
    input_str = input_str.replace(":", "-")
    input_str = input_str.replace("/", "-")
    input_str = "".join(c for c in input_str if c in valid_chars)

    # Remove leading and trailing whitespace
    input_str = input_str.lstrip().rstrip()

    # Remove trailing periods
    input_str = input_str.rstrip(".")

    return input_str


def makeValidFolderPath(input_str):
    # Normalize Unicode and whitespace
    input_str = unicodedata.normalize("NFKC", input_str)
    input_str = input_str.replace("\u00a0", " ")  # NBSP to space
    input_str = re.sub(r"\s+", " ", input_str)

    # Remove invalid characters
    valid_chars = "-_.()/ " + string.ascii_letters + string.digits
    input_str = input_str.replace("+", " ")  # Canvas default for spaces
    input_str = input_str.replace(":", "-")
    input_str = "".join(c for c in input_str if c in valid_chars)

    # Remove leading and trailing whitespace, separators
    input_str = input_str.lstrip().rstrip().strip("/").strip("\\")

    # Remove trailing periods
    input_str = input_str.rstrip(".")

    # Replace path separators with OS default
    input_str = input_str.replace("/", os.sep)

    return input_str


def shortenFileName(string, shorten_by) -> str:
    if not string or shorten_by <= 0:
        return string

    # Shorten string by specified value + 1 for "-" to indicate incomplete file name (trailing periods not allowed)
    string = string[: len(string) - (shorten_by + 1)]

    string = string.rstrip().rstrip(".").rstrip("-")
    string += "-"

    return string


def courseTermFolder(course):
    """The term folder name for a course from GET /courses?include[]=term."""
    # include[]=term returns the term as a JSON object, e.g. {"id": 1, "name": "Fall 2025"}
    term = getattr(course, "term", None)
    return makeValidFilename((term.get("name") or "") if isinstance(term, dict) else "")


def courseCodeFolder(course):
    return makeValidFilename(course.course_code if hasattr(course, "course_code") else "")


def courseFolderNames(courses):
    """Map each course ID to its folder name inside its term folder.

    The folder is the course code. When two courses in the same term have the same
    code (for example two sections of one course), each gets its course ID appended,
    e.g. "CS 101 (12345)". Names are compared case-insensitively because Windows and
    macOS treat "CS 101" and "cs 101" as the same folder.
    """

    def key(course):
        return (courseTermFolder(course).casefold(), courseCodeFolder(course).casefold())

    counts = {}
    for course in courses:
        counts[key(course)] = counts.get(key(course), 0) + 1
    return {
        course.id: courseCodeFolder(course) + (f" ({course.id})" if counts[key(course)] > 1 else "")
        for course in courses
    }


def courseDir(course_view):
    """The folder a course is exported to: <output>/<term>/<course folder>."""
    folder = run.course_folders.get(course_view.course_id, course_view.course_code)
    return os.path.join(run.output_dir, course_view.term, folder)
