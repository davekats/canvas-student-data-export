"""Follow links in course content to Canvas pages and files that no list endpoint returns.

Courses often hide the Pages and Files lists from students, and pages are often only
linked from other pages. Fetching each linked page by its URL name through the API
usually still works, so this follows the links in assignments, pages, announcements
and discussions, then in the pages it finds, until there are no new ones.
"""

import asyncio
import os
import re
from urllib.parse import unquote, urlsplit

import httpx
from bs4 import BeautifulSoup

from canvas_export.client import Forbidden, ResourceDoesNotExist, Unauthorized
from canvas_export.collect.pages import getPageView
from canvas_export.filters import skipFile
from canvas_export.paths import claimDownloadPath, courseDir, makeValidFilename, markFileSaved
from canvas_export.reporting import CanvasErrorHandler, _countError, log
from canvas_export.state import run

COURSE_FILE = re.compile(r"/courses/(\d+)/files/(\d+)(?:/|$)")
# /files/:id, /api/v1/files/:id, /users/:id/files/:id, /groups/:id/files/:id
OTHER_FILE = re.compile(r"/files/(\d+)(?:/|$)")
COURSE_PAGE = re.compile(r"/courses/(\d+)/(?:pages|wiki)/([^/]+)")
# Canvas's editor stores the API address of linked content in data-api-endpoint.
LINK_ATTRIBUTES = ("href", "src", "data-api-endpoint")

LINKED_FILES_FOLDER = "linked files"
NOT_AVAILABLE = (Unauthorized, Forbidden, ResourceDoesNotExist)


def findLinks(html, canvas_host):
    """Return the Canvas files and pages an HTML body links to.

    Files are {file_id: course_id or None}; pages are {(course_id, url_name)}.
    Only relative links and links to canvas_host count.
    """
    files, pages = {}, set()
    if not html:
        return files, pages
    for tag in BeautifulSoup(html, "html.parser").find_all(True):
        for attribute in LINK_ATTRIBUTES:
            value = tag.get(attribute)
            if not isinstance(value, str):
                continue
            url = urlsplit(value.strip())
            if url.scheme not in ("", "http", "https") or (url.hostname and url.hostname != canvas_host):
                continue
            if match := COURSE_FILE.search(url.path):
                files[int(match[2])] = int(match[1])
            elif match := OTHER_FILE.search(url.path):
                files.setdefault(int(match[1]), None)
            elif match := COURSE_PAGE.search(url.path):
                pages.add((int(match[1]), unquote(match[2])))
    return files, pages


def _threadBodies(entries):
    for entry in entries:
        yield entry.body
        yield from _threadBodies(entry.topic_replies)


def _contentBodies(course_view):
    """Every piece of HTML in the course export that can contain links."""
    for assignment in course_view.assignments:
        yield assignment.description
    for page in course_view.pages:
        yield page.body
    for topic in course_view.announcements + course_view.discussions:
        yield topic.body
        yield from _threadBodies(topic.topic_entries)


def _modulePageUrls(course_view):
    return {item.page_url for module in course_view.modules for item in module.items if item.page_url}


async def crawlCourseLinks(course, course_view):
    """Add linked pages to course_view.pages and download linked files the export doesn't have yet."""
    canvas_host = httpx.URL(run.api_url).host
    seen_urls = {page.url for page in course_view.pages}
    seen_ids = {page.id for page in course_view.pages}
    linked_files = {}
    linked_pages = 0

    # Pages that are only in modules are a starting point too.
    to_fetch = _modulePageUrls(course_view) - seen_urls
    bodies = list(_contentBodies(course_view))
    while bodies or to_fetch:
        for body in bodies:
            files, pages = findLinks(body, canvas_host)
            for file_id, course_id in files.items():
                if linked_files.get(file_id) is None:
                    linked_files[file_id] = course_id
            to_fetch |= {url for course_id, url in pages if course_id == course.id}
        to_fetch -= seen_urls
        seen_urls |= to_fetch

        found = await asyncio.gather(*(_fetchLinkedPage(course, url) for url in sorted(to_fetch)))
        to_fetch, bodies = set(), []
        for page in found:
            # A renamed page can be reached by its old and new URL names.
            if page is None or page.id in seen_ids:
                continue
            seen_ids.add(page.id)
            seen_urls.add(page.url)
            course_view.pages.append(page)
            bodies.append(page.body)
            linked_pages += 1

    run.stats.linked_pages_found += linked_pages
    if linked_pages:
        log(f"    Found {linked_pages} pages through links")
    if not run.skip_files:
        saved = run.saved_file_ids.get(course.id, set())
        await _downloadLinkedFiles(course, course_view, {f: c for f, c in linked_files.items() if f not in saved})


async def _fetchLinkedPage(course, url):
    try:
        return await getPageView(course, url)
    except NOT_AVAILABLE:
        # Links to unpublished, locked or deleted pages are common.
        log(f"    Skipping linked page '{url}': it isn't available to you")
        return None
    except Exception as e:
        _logError(e, f"linked page '{url}'")
        return None


async def _downloadLinkedFiles(course, course_view, linked_files):
    if not linked_files:
        return
    files = await asyncio.gather(*(_getFile(file_id, course_id) for file_id, course_id in linked_files.items()))
    files = sorted((f for f in files if f is not None), key=lambda f: f.id)
    if not files:
        return

    log(f"    Downloading {len(files)} files linked from course content")
    folder = os.path.join(courseDir(course_view), LINKED_FILES_FOLDER)
    os.makedirs(folder, exist_ok=True)
    # Files with the same name get their ID added; going by ID keeps the names the same on every run.
    names = set()
    downloads = []
    for file in files:
        name = makeValidFilename(str(getattr(file, "display_name", "") or file.id))
        if name.casefold() in names:
            name = f"{file.id}_{name}"
        names.add(name.casefold())
        downloads.append(_downloadLinkedFile(course, file, os.path.join(folder, name)))
    await asyncio.gather(*downloads)


async def _getFile(file_id, course_id):
    path = f"courses/{course_id}/files/{file_id}" if course_id else f"files/{file_id}"
    try:
        file = await run.client.get(path)
    except NOT_AVAILABLE:
        log(f"    Skipping linked file {file_id}: it isn't available to you")
        return None
    except Exception as e:
        _logError(e, f"linked file {file_id}")
        return None
    if not getattr(file, "url", None):
        # Locked files have no download URL.
        log(f"    Skipping linked file '{getattr(file, 'display_name', file_id)}': it is locked")
        return None
    if skipFile(getattr(file, "display_name", file_id), getattr(file, "size", None), log):
        return None
    return file


async def _downloadLinkedFile(course, file, path):
    if claimDownloadPath(path):
        try:
            await run.client.download(file.url, path)
        except Exception as e:
            _logError(e, f"linked file download for {file.display_name}")
            return
        run.stats.linked_files_downloaded += 1
        log(f"      ✓ Saved linked file: {os.path.basename(path)}")
    else:
        log(f"      ✓ Already exists: {os.path.basename(path)}")
    markFileSaved(course.id, file.id)


def _logError(exception, what):
    error_type, message = CanvasErrorHandler.handle_canvas_exception(exception, what)
    CanvasErrorHandler.log_error(error_type, message, verbose=run.verbose, exception=exception)
    _countError(error_type)
