"""HTML snapshots of Canvas pages, captured with SingleFile."""

import itertools
import os
import re

from bs4 import BeautifulSoup

from canvas_export.paths import MAX_FOLDER_NAME_SIZE, makeValidFilename, shortenFileName
from canvas_export.singlefile import download_page
from canvas_export.state import run


def _download_page_if_not_exists(url, output_path, cookies_path, additional_args=(), verbose=False):
    """
    Downloads a single HTML page if it doesn't exist, updating stats.
    Returns True if downloaded, False otherwise.
    """
    if run.stop_html_downloads:
        return False

    filename = os.path.basename(output_path)
    print(f"    Downloading: {filename}...")

    if not os.path.exists(output_path):
        output_dir = os.path.dirname(output_path)
        os.makedirs(output_dir, exist_ok=True)

        try:
            download_page(url, cookies_path, output_dir, filename, additional_args, verbose)
            run.stats.html_pages_downloaded += 1
            print(f"      ✓ Saved: {filename}")
            return True
        except Exception as e:
            print(f"      ❌ Failed: {e}")
            run.stats.error_count += 1
            if "Authentication failed" in str(e):
                print("      Stopping all subsequent HTML downloads.")
                run.stop_html_downloads = True
            return False
    else:
        print(f"      ✓ Already exists: {filename}")
        return True  # Return True because the file exists, which is a success condition for the caller


def downloadCourseHTML(api_url, cookies_path, verbose=False):
    if not cookies_path or run.stop_html_downloads:
        return 0

    course_list_path = os.path.join(run.output_dir, "course_list.html")
    url = f"{api_url}/courses/"

    if _download_page_if_not_exists(url, course_list_path, cookies_path, verbose=verbose):
        return 1
    return 0


def downloadCourseHomePageHTML(api_url, course_view, cookies_path, verbose=False):
    if not cookies_path or run.stop_html_downloads:
        return 0

    dl_dir = os.path.join(run.output_dir, course_view.term, course_view.course_code)
    homepage_path = os.path.join(dl_dir, "homepage.html")
    url = f"{api_url}/courses/{course_view.course_id}"

    if _download_page_if_not_exists(url, homepage_path, cookies_path, verbose=verbose):
        return 1
    return 0


def downloadCourseGradesHTML(api_url, course_view, cookies_path, verbose=False):
    if not cookies_path or run.stop_html_downloads:
        return 0

    dl_dir = os.path.join(run.output_dir, course_view.term, course_view.course_code)
    grades_path = os.path.join(dl_dir, "grades.html")
    url = f"{api_url}/courses/{course_view.course_id}/grades"
    additional_args = ("--remove-hidden-elements=false",)

    if _download_page_if_not_exists(url, grades_path, cookies_path, additional_args, verbose=verbose):
        # We only proceed with BeautifulSoup modifications if the file was newly downloaded or already existed.
        with open(grades_path, "r+t", encoding="utf-8") as grades_file:
            grades_html = BeautifulSoup(grades_file, "html.parser")

            button = grades_html.select_one("#show_all_details_button")
            if button is not None:
                button_class = button.get_attribute_list("class", [])
                if "showAll" not in button_class:
                    button_class.append("showAll")
                button["class"] = button_class
                button.string = "Hide All Details"  # Unfortunately this cannot handle i18n.

            assignments = grades_html.select("tr.student_assignment.editable")
            for assignment in assignments:
                assignment_id = str(assignment.get("id", "")).removeprefix("submission_")
                muted = str(assignment.get("data-muted", "")).casefold() in {"true"}
                if not muted:
                    for element in itertools.chain(
                        grades_html.select(f"#comments_thread_{assignment_id}"),
                        grades_html.select(f"#rubric_{assignment_id}"),
                        grades_html.select(f"#grade_info_{assignment_id}"),
                        grades_html.select(f"#final_grade_info_{assignment_id}"),
                        grades_html.select(f".parent_assignment_id_{assignment_id}"),
                    ):
                        element_style = str(element.get("style", ""))
                        element_style = re.sub(r"display:\s*none", "", element_style)
                        element["style"] = element_style

                    assignment_arrow = grades_html.select_one(f"#parent_assignment_id_{assignment_id} i")
                    if assignment_arrow is not None:
                        assignment_arrow_class = assignment_arrow.get_attribute_list("class", [])
                        assignment_arrow_class.remove("icon-arrow-open-end")
                        assignment_arrow_class.append("icon-arrow-open-down")
                        assignment_arrow["class"] = assignment_arrow_class

            grades_file.seek(0)
            grades_file.write(grades_html.prettify(formatter="html"))
            grades_file.truncate()
        return 1
    return 0


def downloadAssignmentPages(api_url, course_view, cookies_path, verbose=False):
    pages_saved = 0
    if not cookies_path or not course_view.assignments or run.stop_html_downloads:
        return pages_saved

    base_assign_dir = os.path.join(run.output_dir, course_view.term, course_view.course_code, "assignments")

    # Download assignment list page
    assignment_list_path = os.path.join(base_assign_dir, "assignment_list.html")
    list_url = f"{api_url}/courses/{course_view.course_id}/assignments/"
    if _download_page_if_not_exists(list_url, assignment_list_path, cookies_path, verbose=verbose):
        pages_saved += 1

    for assignment in course_view.assignments:
        assignment_title = makeValidFilename(str(assignment.title))
        assignment_title = shortenFileName(assignment_title, len(assignment_title) - MAX_FOLDER_NAME_SIZE)
        assign_dir = os.path.join(base_assign_dir, assignment_title)

        if assignment.html_url:
            assignment_page_path = os.path.join(assign_dir, "assignment.html")
            if _download_page_if_not_exists(assignment.html_url, assignment_page_path, cookies_path, verbose=verbose):
                pages_saved += 1

        for submission in assignment.submissions:
            submission_dir = assign_dir

            if len(assignment.submissions) != 1:
                submission_dir = os.path.join(assign_dir, str(submission.user_id))

            if submission.preview_url:
                submission_page_path = os.path.join(submission_dir, "submission.html")
                if _download_page_if_not_exists(
                    submission.preview_url, submission_page_path, cookies_path, verbose=verbose
                ):
                    pages_saved += 1

            if (
                submission.attempt
                and submission.attempt > 1
                and assignment.updated_url
                and assignment.html_url
                and assignment.html_url.rstrip("/") != assignment.updated_url.rstrip("/")
            ):
                attempts_dir = os.path.join(assign_dir, "attempts")

                for i in range(submission.attempt):
                    filename = f"attempt_{i + 1}.html"
                    attempt_path = os.path.join(attempts_dir, filename)
                    attempt_url = f"{assignment.updated_url}/history?version={i + 1}"
                    if _download_page_if_not_exists(attempt_url, attempt_path, cookies_path, verbose=verbose):
                        pages_saved += 1
    return pages_saved


def downloadCourseModulePages(api_url, course_view, cookies_path, verbose=False):
    pages_saved = 0
    if not cookies_path or not course_view.modules or run.stop_html_downloads:
        return pages_saved

    modules_dir = os.path.join(run.output_dir, course_view.term, course_view.course_code, "modules")

    # Downloads the modules page
    module_list_path = os.path.join(modules_dir, "modules_list.html")
    list_url = f"{api_url}/courses/{course_view.course_id}/modules/"
    if _download_page_if_not_exists(list_url, module_list_path, cookies_path, verbose=verbose):
        pages_saved += 1

    for module in course_view.modules:
        for item in module.items:
            module_name = makeValidFilename(str(module.name))
            module_name = shortenFileName(module_name, len(module_name) - MAX_FOLDER_NAME_SIZE)
            items_dir = os.path.join(modules_dir, module_name)

            if item.url:
                filename = makeValidFilename(str(item.title)) + ".html"
                module_item_path = os.path.join(items_dir, filename)
                if _download_page_if_not_exists(item.url, module_item_path, cookies_path, verbose=verbose):
                    pages_saved += 1
    return pages_saved


def downloadCourseAnnouncementPages(api_url, course_view, cookies_path, verbose=False):
    pages_saved = 0
    if not cookies_path or not course_view.announcements or run.stop_html_downloads:
        return pages_saved

    base_announce_dir = os.path.join(run.output_dir, course_view.term, course_view.course_code, "announcements")

    # Download announcement list
    announcement_list_path = os.path.join(base_announce_dir, "announcement_list.html")
    list_url = f"{api_url}/courses/{course_view.course_id}/announcements/"
    if _download_page_if_not_exists(list_url, announcement_list_path, cookies_path, verbose=verbose):
        pages_saved += 1

    for announcement in course_view.announcements:
        if not announcement.url:
            continue

        announcements_title = makeValidFilename(str(announcement.title))
        announcements_title = shortenFileName(announcements_title, len(announcements_title) - MAX_FOLDER_NAME_SIZE)
        announce_dir = os.path.join(base_announce_dir, announcements_title)

        if not os.path.exists(announce_dir):
            os.makedirs(announce_dir)

        for i in range(announcement.amount_pages):
            filename = f"announcement_{i + 1}.html"
            page_path = os.path.join(announce_dir, filename)
            page_url = f"{announcement.url}/page-{i + 1}"
            if _download_page_if_not_exists(page_url, page_path, cookies_path, verbose=verbose):
                pages_saved += 1
    return pages_saved


def downloadCourseDiscussionPages(api_url, course_view, cookies_path, verbose=False):
    pages_saved = 0
    if not cookies_path or not course_view.discussions or run.stop_html_downloads:
        return pages_saved

    base_discussion_dir = os.path.join(run.output_dir, course_view.term, course_view.course_code, "discussions")

    # Download discussion list
    discussion_list_path = os.path.join(base_discussion_dir, "discussion_list.html")
    list_url = f"{api_url}/courses/{course_view.course_id}/discussion_topics/"
    if _download_page_if_not_exists(list_url, discussion_list_path, cookies_path, verbose=verbose):
        pages_saved += 1

    for discussion in course_view.discussions:
        if not discussion.url:
            continue

        discussion_title = makeValidFilename(str(discussion.title))
        discussion_title = shortenFileName(discussion_title, len(discussion_title) - MAX_FOLDER_NAME_SIZE)
        discussion_dir = os.path.join(base_discussion_dir, discussion_title)

        if not os.path.exists(discussion_dir):
            os.makedirs(discussion_dir)

        for i in range(discussion.amount_pages):
            filename = f"discussion_{i + 1}.html"
            page_path = os.path.join(discussion_dir, filename)
            page_url = f"{discussion.url}/page-{i + 1}"
            if _download_page_if_not_exists(page_url, page_path, cookies_path, verbose=verbose):
                pages_saved += 1
    return pages_saved
