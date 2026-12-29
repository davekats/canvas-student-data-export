"""Course pages."""

import asyncio

import dateutil.parser

from canvas_export.client import Forbidden, Unauthorized
from canvas_export.reporting import CanvasErrorHandler, _collectResults, log
from canvas_export.state import run
from canvas_export.views import DATE_TEMPLATE, pageView


async def getCoursePageUrls(course):
    page_urls = []

    try:
        # Get all pages
        pages = await run.client.getAll(f"courses/{course.id}/pages")

        for page in pages:
            if hasattr(page, "url"):
                page_urls.append(str(page.url))
    except (Unauthorized, Forbidden):
        # Many courses hide the Pages list from students; linked pages are still found by following links.
        followed = "" if run.skip_linked else " Pages linked from other content are still exported."
        log(f"    Note: This course hides its list of pages.{followed}")
        run.stats.student_limitation_warnings += 1
    except Exception as e:
        error_msg = str(e)
        if "Not Found" not in error_msg:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "page URL retrieval")
            CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose)
            if error_type != "student_limitation":
                run.stats.error_count += 1
            else:
                run.stats.student_limitation_warnings += 1

    return page_urls


async def findCoursePages(course):
    # Get all page URLs
    page_urls = await getCoursePageUrls(course)

    results = await asyncio.gather(*(getPageView(course, url) for url in page_urls), return_exceptions=True)
    return _collectResults(results, "page download")


async def getPageView(course, url):
    page = await run.client.get(f"courses/{course.id}/pages/{url}")

    page_view = pageView()

    # ID
    # Canvas calls a page's ID "page_id"
    page_view.id = getattr(page, "page_id", getattr(page, "id", 0))

    # URL name; a renamed page answers its old URL with its new one
    page_view.url = str(getattr(page, "url", url))

    # Title
    page_view.title = str(page.title) if hasattr(page, "title") else ""
    # Body
    page_view.body = str(page.body) if hasattr(page, "body") else ""
    # Date created
    try:
        page_view.created_date = (
            dateutil.parser.parse(page.created_at).strftime(DATE_TEMPLATE) if hasattr(page, "created_at") else ""
        )
    except (ValueError, TypeError):
        page_view.created_date = ""

    # Date last updated
    try:
        page_view.last_updated_date = (
            dateutil.parser.parse(page.updated_at).strftime(DATE_TEMPLATE) if hasattr(page, "updated_at") else ""
        )
    except (ValueError, TypeError):
        page_view.last_updated_date = ""

    run.stats.pages_found += 1
    return page_view
