"""Command-line entry point."""

import argparse
import asyncio
import os
import sys

import jsonpickle

from canvas_export import __version__, state
from canvas_export.collect.courses import exportAllCourses
from canvas_export.config import (
    _load_credentials,
    _normalize_api_url,
    _parse_extensions,
    _parse_size,
    _student_enrollments_only,
)
from canvas_export.diagnose import diagnose
from canvas_export.singlefile import override_chrome_path, override_singlefile_timeout
from canvas_export.snapshots import (
    downloadAssignmentPages,
    downloadCourseAnnouncementPages,
    downloadCourseDiscussionPages,
    downloadCourseGradesHTML,
    downloadCourseHomePageHTML,
    downloadCourseHTML,
    downloadCourseModulePages,
)
from canvas_export.state import run


def main():
    print("Welcome to the Canvas Student Data Export Tool\n")

    parser = argparse.ArgumentParser(description="Export nearly all of a student's Canvas LMS data.")
    parser.add_argument("-c", "--config", help="Path to YAML credentials file (default: credentials.yml)")
    parser.add_argument(
        "-o", "--output", default="./output", help="Directory to store exported data (default: ./output)"
    )
    parser.add_argument(
        "-j", "--concurrency", type=int, default=8, help="Maximum number of concurrent Canvas requests (default: 8)"
    )
    parser.add_argument("--singlefile", action="store_true", help="Enable HTML snapshot capture with SingleFile.")
    parser.add_argument(
        "--user-files",
        action="store_true",
        help="Also download your own files from Canvas (My Files), including files from courses you can no longer see.",
    )
    parser.add_argument(
        "--skip-submissions", action="store_true", help="Don't export assignment submissions or their attachments."
    )
    parser.add_argument(
        "--skip-files",
        action="store_true",
        help="Don't download any files (course files, module files, linked files, submission attachments).",
    )
    parser.add_argument(
        "--max-file-size",
        metavar="SIZE",
        help="Don't download files larger than this, e.g. 100MB or 1.5GB (also MAX_FILE_SIZE in the credentials file).",
    )
    parser.add_argument(
        "--skip-extensions",
        metavar="LIST",
        help="Don't download files with these extensions, e.g. mp4,mov (also SKIP_EXTENSIONS in the credentials file).",
    )
    parser.add_argument(
        "--skip-linked",
        action="store_true",
        help="Don't follow links in course content to pages and files that Canvas doesn't list.",
    )
    parser.add_argument(
        "-y", "--yes", action="store_true", help="Don't stop to ask for confirmation (for scripts and scheduled runs)."
    )
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="Check the setup without exporting anything, and print a report to paste into an issue.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose output for debugging.")
    parser.add_argument("--version", action="version", version=f"Canvas Student Data Export Tool {__version__}")

    args = parser.parse_args()
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")
    if args.user_files and args.skip_files:
        parser.error("--user-files and --skip-files can't be used together")

    if args.config is None:
        # The default used to be credentials.yaml; keep reading it when it's the only one present.
        use_legacy_name = not os.path.exists("credentials.yml") and os.path.exists("credentials.yaml")
        args.config = "credentials.yaml" if use_legacy_name else "credentials.yml"

    # Load credentials from YAML
    creds = _load_credentials(args.config)

    # Validate credentials: API_KEY or COOKIES_PATH authenticates API requests
    missing = [] if creds.get("API_URL") else ["API_URL"]
    if not creds.get("API_KEY") and not creds.get("COOKIES_PATH"):
        missing.append("API_KEY or COOKIES_PATH")

    # COOKIES_PATH is also required for SingleFile snapshots
    if args.singlefile and creds.get("API_KEY") and not creds.get("COOKIES_PATH"):
        missing.append("COOKIES_PATH")

    if missing:
        print(f"Error: {args.config} is missing required field(s): {', '.join(missing)}.")
        print("Copy credentials.yml.example to credentials.yml and fill it in.")
        sys.exit(1)

    api_url, notes = _normalize_api_url(creds["API_URL"])
    for note in notes:
        print(f"Warning: {note}")
    api_key = str(creds.get("API_KEY") or "").strip()  # Remove leading/trailing whitespace which is a common issue
    cookies_path = creds.get("COOKIES_PATH") or ""
    # Optional: only used to warn when the credentials belong to a different user
    user_id = creds.get("USER_ID", 0)
    courses_to_skip = creds.get("COURSES_TO_SKIP", [])

    if cookies_path and (not api_key or args.singlefile) and not os.path.exists(cookies_path):
        print(f"Error: cookies file not found: {cookies_path}")
        sys.exit(1)

    try:
        student_enrollments_only = _student_enrollments_only(creds)
    except ValueError as e:
        print(f"Error: {e}.")
        sys.exit(1)

    # File filters: the command line wins over the credentials file
    try:
        size_setting = args.max_file_size if args.max_file_size is not None else creds.get("MAX_FILE_SIZE")
        max_file_size = _parse_size(size_setting) if size_setting not in (None, "") else 0
    except ValueError as e:
        print(f"Error: MAX_FILE_SIZE / --max-file-size: {e}.")
        sys.exit(1)
    skip_extensions = _parse_extensions(
        args.skip_extensions if args.skip_extensions is not None else creds.get("SKIP_EXTENSIONS")
    )

    chrome_path_override = creds.get("CHROME_PATH")
    if chrome_path_override:
        override_chrome_path(chrome_path_override)

    # Optional: Override SingleFile capture timeout (in seconds)
    singlefile_timeout_override = creds.get("SINGLEFILE_TIMEOUT")
    if singlefile_timeout_override is not None:
        try:
            override_singlefile_timeout(float(singlefile_timeout_override))
        except (ValueError, TypeError):
            print(f"Warning: Invalid SINGLEFILE_TIMEOUT value in {args.config}; using default.")

    state.reset(
        api_url=api_url,
        api_key=api_key,
        cookies_path=cookies_path,
        user_id=user_id,
        courses_to_skip=courses_to_skip,
        output_dir=args.output,
        verbose=args.verbose,
        concurrency=args.concurrency,
        skip_submissions=args.skip_submissions,
        skip_files=args.skip_files,
        skip_linked=args.skip_linked,
        user_files=args.user_files,
        max_file_size=max_file_size,
        skip_extensions=skip_extensions,
    )

    if args.diagnose:
        asyncio.run(diagnose(student_enrollments_only))
        return

    if args.singlefile:
        print("Note: --singlefile is enabled. Please ensure your browser cookies")
        print("      are fresh by logging into Canvas and then re-exporting")
        print("      them using the chrome extension right before running this script.\n")
        # Pause so cookies can be refreshed first, unless told not to or nobody is there to press Enter.
        if not args.yes and sys.stdin.isatty():
            input("Press Enter to continue...")

    all_courses_views = asyncio.run(exportAllCourses(student_enrollments_only))

    # SingleFile drives a real browser per page, so snapshots run one at a time
    # after the concurrent API export.
    if args.singlefile:
        print("Capturing HTML snapshots with SingleFile\n")
        print("  Downloading course list page")
        downloadCourseHTML(api_url, cookies_path, verbose=args.verbose)

        for course_view in all_courses_views:
            html_pages_saved_in_course = 0
            print(f"Working on: {course_view.term}: {course_view.name}")

            print("  Downloading course home page")
            html_pages_saved_in_course += downloadCourseHomePageHTML(
                api_url, course_view, cookies_path, verbose=args.verbose
            )

            print("  Downloading course grades")
            html_pages_saved_in_course += downloadCourseGradesHTML(
                api_url, course_view, cookies_path, verbose=args.verbose
            )

            print("  Downloading assignment pages")
            html_pages_saved_in_course += downloadAssignmentPages(
                api_url, course_view, cookies_path, verbose=args.verbose
            )

            print("  Downloading course module pages")
            html_pages_saved_in_course += downloadCourseModulePages(
                api_url, course_view, cookies_path, verbose=args.verbose
            )

            print("  Downloading course announcements pages")
            html_pages_saved_in_course += downloadCourseAnnouncementPages(
                api_url, course_view, cookies_path, verbose=args.verbose
            )

            print("  Downloading course discussion pages")
            html_pages_saved_in_course += downloadCourseDiscussionPages(
                api_url, course_view, cookies_path, verbose=args.verbose
            )

            print(f"    • {html_pages_saved_in_course} HTML snapshots saved\n")

    print("Exporting data from all courses combined as one file: all_output.json")
    # keys=True only changes non-string dict keys, and Canvas data (parsed JSON) has none.
    json_str = jsonpickle.encode(all_courses_views, unpicklable=False, keys=True, indent=4)

    all_output_path = os.path.join(run.output_dir, "all_output.json")

    with open(all_output_path, "w") as out_file:
        out_file.write(json_str)

    run.stats.json_files_created += 1
    print(f"Combined JSON data exported to: {all_output_path}")

    print("\nProcess complete. All canvas data exported!")
    print(run.stats.summary(run.output_dir, singlefile_enabled=args.singlefile))
