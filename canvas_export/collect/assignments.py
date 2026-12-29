"""Assignments, submissions and submission attachments."""

import asyncio
import os

import dateutil.parser

from canvas_export.client import Forbidden, ResourceDoesNotExist, Unauthorized, _submissionObject
from canvas_export.filters import skipFile
from canvas_export.paths import MAX_FOLDER_NAME_SIZE, claimDownloadPath, courseDir, makeValidFilename, shortenFileName
from canvas_export.reporting import CanvasErrorHandler, _collectResults, log
from canvas_export.state import run
from canvas_export.views import DATE_TEMPLATE, assignmentView, attachmentView, submissionView


async def download_submission_attachments(course, course_view):
    if run.skip_files:
        return

    course_dir = courseDir(course_view)

    # Create directory if not present
    if not os.path.exists(course_dir):
        os.makedirs(course_dir)

    downloads = []
    for assignment in course_view.assignments:
        for submission in assignment.submissions:
            attachments = [a for a in submission.attachments if not skipFile(a.filename, a.size, log)]
            assignment_title = makeValidFilename(str(assignment.title))
            assignment_title = shortenFileName(assignment_title, len(assignment_title) - MAX_FOLDER_NAME_SIZE)
            attachment_dir = os.path.join(course_dir, "assignments", assignment_title)
            if len(assignment.submissions) != 1:
                attachment_dir = os.path.join(attachment_dir, str(submission.user_id))
            if (not os.path.exists(attachment_dir)) and attachments:
                os.makedirs(attachment_dir)
            for attachment in attachments:
                filepath = os.path.join(
                    attachment_dir, makeValidFilename(str(attachment.id) + "_" + attachment.filename)
                )
                downloads.append(downloadSubmissionAttachment(attachment, filepath))

    await asyncio.gather(*downloads)


async def downloadSubmissionAttachment(attachment, filepath):
    log(f"    Downloading attachment: {attachment.filename}...")
    if claimDownloadPath(filepath):
        try:
            await run.client.download(attachment.url, filepath)
            run.stats.attachments_downloaded += 1
            log(f"      ✓ Saved: {attachment.filename}")
        except Exception as e:
            log(f"      ❌ Failed to download {attachment.filename}: {e}")
            run.stats.error_count += 1
    else:
        log(f"      ✓ Already exists: {attachment.filename}")


async def findCourseAssignments(course):
    try:
        # Get all assignments
        assignments_list = await run.client.getAll(f"courses/{course.id}/assignments")
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "course assignments processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
        run.stats.error_count += 1
        return []

    results = await asyncio.gather(
        *(getAssignmentView(course, assignment) for assignment in assignments_list),
        return_exceptions=True,
    )
    return _collectResults(results, "course assignments processing")


async def getAssignmentView(course, assignment):

    # Create a new assignment view
    assignment_view = assignmentView()

    # ID
    assignment_view.id = assignment.id if hasattr(assignment, "id") else 0

    # Title
    assignment_view.title = makeValidFilename(str(assignment.name)) if hasattr(assignment, "name") else ""
    # Description
    assignment_view.description = str(assignment.description) if hasattr(assignment, "description") else ""

    # Assigned date
    try:
        assignment_view.assigned_date = (
            dateutil.parser.parse(assignment.created_at).strftime(DATE_TEMPLATE)
            if hasattr(assignment, "created_at") and assignment.created_at
            else ""
        )
    except (ValueError, TypeError):
        assignment_view.assigned_date = ""

    # Due date
    try:
        assignment_view.due_date = (
            dateutil.parser.parse(assignment.due_at).strftime(DATE_TEMPLATE)
            if hasattr(assignment, "due_at") and assignment.due_at
            else ""
        )
    except (ValueError, TypeError):
        assignment_view.due_date = ""

    # HTML Url
    assignment_view.html_url = assignment.html_url if hasattr(assignment, "html_url") else ""
    # External URL
    assignment_view.ext_url = str(assignment.url) if hasattr(assignment, "url") else ""
    # Other URL (more up-to-date)
    assignment_view.updated_url = (
        str(assignment.submissions_download_url).split("submissions?")[0]
        if hasattr(assignment, "submissions_download_url")
        else ""
    )

    if run.skip_submissions:
        run.stats.assignments_found += 1
        return assignment_view

    submissions_path = f"courses/{course.id}/assignments/{assignment.id}/submissions"
    try:
        try:  # Download all submissions for entire class
            submissions = await run.client.getAll(submissions_path, factory=_submissionObject)
        except (Unauthorized, Forbidden) as e:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "class submission download")
            if error_type == "student_limitation":
                run.stats.student_limitation_warnings += 1
                if not run.own_submission_note_shown:
                    run.own_submission_note_shown = True
                    log(
                        f"    Note: Not authorized to download every student's assignment submission. Downloading submission for user {run.user_id} only."
                    )
            else:
                CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
                run.stats.error_count += 1

            # Download submission for this user only
            submissions = [await run.client.get(f"{submissions_path}/self", factory=_submissionObject)]
        submissions[0]  # throw error if no submissions found at all but without error
    except (ResourceDoesNotExist, NameError, IndexError) as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "submission retrieval")
        CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
        run.stats.error_count += 1
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "submission retrieval")
        CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
        run.stats.error_count += 1
    else:
        try:
            for submission in submissions:
                sub_view = submissionView()

                # Submission ID
                sub_view.id = submission.id if hasattr(submission, "id") else 0

                # My grade
                sub_view.grade = str(submission.grade) if hasattr(submission, "grade") else ""
                # My raw score
                sub_view.raw_score = str(submission.score) if hasattr(submission, "score") else ""
                # Total possible score
                sub_view.total_possible_points = (
                    str(assignment.points_possible) if hasattr(assignment, "points_possible") else ""
                )
                # Submission comments
                sub_view.submission_comments = (
                    str(submission.submission_comments) if hasattr(submission, "submission_comments") else ""
                )
                # Attempt
                sub_view.attempt = (
                    submission.attempt if hasattr(submission, "attempt") and submission.attempt is not None else 0
                )
                # User ID
                sub_view.user_id = str(submission.user_id) if hasattr(submission, "user_id") else ""

                # Submission URL
                sub_view.preview_url = str(submission.preview_url) if hasattr(submission, "preview_url") else ""
                #   External URL
                sub_view.ext_url = str(submission.url) if hasattr(submission, "url") else ""

                attachment_count = len(submission.attachments)
                if attachment_count > 0:
                    log(f"        Found {attachment_count} attachments")
                for attachment in submission.attachments:
                    attach_view = attachmentView()
                    attach_view.url = attachment.url
                    attach_view.id = attachment.id
                    attach_view.filename = attachment.filename
                    attach_view.size = getattr(attachment, "size", None) or 0
                    sub_view.attachments.append(attach_view)
                assignment_view.submissions.append(sub_view)
                run.stats.submissions_found += 1
        except Exception as e:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "submission processing")
            CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
            run.stats.error_count += 1

    run.stats.assignments_found += 1
    return assignment_view
