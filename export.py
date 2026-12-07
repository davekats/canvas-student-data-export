# built in
import asyncio
import contextvars
import http.cookiejar
import json
import os
import itertools
import random
import re
import string
import traceback
import unicodedata
import argparse
import sys
from types import SimpleNamespace

# external
from bs4 import BeautifulSoup
from singlefile import download_page, override_chrome_path, override_singlefile_timeout
import dateutil.parser
import httpx
import jsonpickle
import yaml


# Canvas API errors, classified by HTTP status the same way canvasapi does.
class CanvasException(Exception):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class InvalidAccessToken(CanvasException):
    pass


class Unauthorized(CanvasException):
    pass


class Forbidden(CanvasException):
    pass


class ResourceDoesNotExist(CanvasException):
    pass


def _canvasObject(data):
    """Wrap a JSON object like canvasapi does: top-level keys become attributes, nested values stay as-is."""
    return SimpleNamespace(**data)


def _submissionObject(data):
    """Like canvasapi's Submission: `attachments` is always present, as a list of objects."""
    submission = _canvasObject(data)
    submission.attachments = [_canvasObject(a) for a in data.get("attachments") or []]
    return submission


class CanvasClient:
    """Async Canvas REST client.

    Authenticates with an API access token if one is given, otherwise with
    browser session cookies (for schools that don't let students create tokens).

    Every HTTP request (API calls and file downloads) holds one slot of a shared
    semaphore, which bounds the load put on Canvas no matter how many courses,
    assignments, or files are being processed concurrently.
    """

    MAX_RETRIES = 5
    # Rate limits (429, and 403 "Rate Limit Exceeded" below) and temporary server problems
    RETRY_STATUSES = {429, 502, 503, 504}

    def __init__(self, base_url, max_concurrency, api_key="", cookies_path=""):
        headers = {"Accept": "application/json"}
        cookies = None
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        else:
            cookies = http.cookiejar.MozillaCookieJar(cookies_path)
            # Exported session cookies have expiry 0; keep them anyway.
            cookies.load(ignore_discard=True, ignore_expires=True)
            # The cookie jar treats expiry 0 as already expired and would never send
            # these cookies. Mark them as session cookies (no expiry) instead.
            for cookie in cookies:
                if cookie.expires == 0:
                    cookie.expires = None
        self._http = httpx.AsyncClient(
            base_url=base_url + "/api/v1/",
            cookies=cookies,
            headers=headers,
            follow_redirects=True,
            timeout=httpx.Timeout(60.0, connect=15.0),
            limits=httpx.Limits(max_connections=max_concurrency),
        )
        self._semaphore = asyncio.Semaphore(max_concurrency)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        await self._http.aclose()

    @classmethod
    def _shouldRetry(cls, response):
        return response.status_code in cls.RETRY_STATUSES or (
            response.status_code == 403 and "Rate Limit Exceeded" in response.text
        )

    @staticmethod
    def _raiseForStatus(response):
        code = response.status_code
        if code < 400:
            return
        if code == 401:
            # Expired/invalid session cookies answer {"status": "unauthenticated"};
            # a lacking permission answers {"status": "unauthorized"}.
            if "WWW-Authenticate" in response.headers or "unauthenticated" in response.text:
                raise InvalidAccessToken(response.text, code)
            raise Unauthorized(response.text, code)
        if code == 403:
            raise Forbidden(response.text, code)
        if code == 404:
            raise ResourceDoesNotExist("Not Found", code)
        raise CanvasException(f"Encountered an error: status code {code}", code)

    @staticmethod
    async def _save(response, path):
        # Stream into a temp file so a failed download never leaves a partial file behind.
        temp_path = path + ".part"
        try:
            with open(temp_path, "wb") as out_file:
                async for chunk in response.aiter_bytes():
                    out_file.write(chunk)
        except BaseException:
            if os.path.exists(temp_path):
                os.remove(temp_path)
            raise
        os.replace(temp_path, path)

    async def _request(self, url, params=None, save_to=None):
        for attempt in range(self.MAX_RETRIES + 1):
            last_attempt = attempt == self.MAX_RETRIES
            try:
                async with self._semaphore:
                    async with self._http.stream("GET", url, params=params) as response:
                        if response.is_success and save_to is not None:
                            await self._save(response, save_to)
                            return response
                        await response.aread()
            except httpx.TransportError:
                # Dropped connections and timeouts are usually temporary.
                if last_attempt:
                    raise
            else:
                if last_attempt or not self._shouldRetry(response):
                    break
            # Back off outside the semaphore so other requests keep flowing.
            await asyncio.sleep(min(2**attempt, 30) + random.random())
        self._raiseForStatus(response)
        return response

    @staticmethod
    def _json(response):
        # Canvas prefixes JSON with "while(1);" for cookie-authenticated requests unless
        # the request asks for application/json (which this client always does). Strip
        # it anyway in case a server or proxy ignores the Accept header.
        text = response.text
        if text.startswith("while(1);"):
            text = text[len("while(1);") :]
        return json.loads(text)

    async def get(self, path, factory=_canvasObject, **params):
        """GET a single API object."""
        response = await self._request(path, params)
        return factory(self._json(response))

    async def getAll(self, path, factory=_canvasObject, **params):
        """GET every page of a paginated API list, following the Link: rel="next" headers."""
        items = []
        url, params = path, {"per_page": 100, **params}
        while url:
            response = await self._request(url, params)
            items.extend(factory(item) for item in self._json(response))
            url, params = response.links.get("next", {}).get("url"), None
        return items

    async def download(self, url, path):
        """Download an absolute URL (e.g. a file's `url`) to path."""
        await self._request(url, save_to=path)


# Courses are exported concurrently. Each course task collects its console output
# here and prints it as one block when the course finishes; outside a course task
# log() prints immediately.
_course_log = contextvars.ContextVar("course_log", default=None)


def log(message=""):
    buffer = _course_log.get()
    if buffer is None:
        print(message)
    else:
        buffer.append(message)


# Destination paths claimed by a download in this run. Concurrent tasks can resolve
# to the same file (e.g. one file linked from two module items); only one fetches it.
_claimed_paths = set()


def claimDownloadPath(path):
    """Return True if the caller should download to path: it is neither on disk nor already claimed."""
    if path in _claimed_paths or os.path.exists(path):
        return False
    _claimed_paths.add(path)
    return True


# Canvas API Error Handling Utility
class CanvasErrorHandler:
    @staticmethod
    def handle_canvas_exception(e, operation_description="operation"):
        """
        Handle Canvas API exceptions with appropriate messaging and classification.
        Returns (error_type, message)
        """
        if isinstance(e, InvalidAccessToken):
            return (
                "authentication",
                "Canvas rejected the credentials. Check API_KEY in your credentials file, or if you use COOKIES_PATH, log into Canvas and re-export your cookies.",
            )

        elif isinstance(e, Unauthorized):
            # Check if this is a known student limitation
            if "submission" in operation_description.lower():
                return (
                    "student_limitation",
                    f"Not authorized to download every student's assignment submission. This is normal for student accounts.",
                )
            elif "file" in operation_description.lower():
                return (
                    "student_limitation",
                    f"Not authorized to download some course files. This is normal for student accounts.",
                )
            else:
                return (
                    "authorization",
                    f"Not authorized to perform {operation_description}. Check your Canvas permissions.",
                )

        elif isinstance(e, Forbidden):
            return (
                "student_limitation",
                f"Access forbidden for {operation_description}. This may be normal for student accounts.",
            )

        elif isinstance(e, ResourceDoesNotExist):
            return "not_found", f"Resource not found for {operation_description}. It may have been deleted or moved."

        elif isinstance(e, CanvasException):
            return "canvas_error", f"Canvas API error during {operation_description}: {str(e)}"

        else:
            return "unknown_error", f"Unexpected error during {operation_description}: {str(e)}"

    @staticmethod
    def log_error(error_type, message, show_details=True, verbose=False, exception=None):
        """Log error messages with appropriate formatting. Pass `exception` when not called from its except block."""
        if error_type == "student_limitation":
            if show_details:
                log(f"    Note: {message}")
        elif error_type == "not_found":
            log(f"    Skipping: {message}")
        elif error_type in ["authentication", "authorization", "canvas_error", "unknown_error"]:
            log(f"    ERROR: {message}")
            if verbose:
                if exception is not None:
                    log(
                        "".join(
                            traceback.format_exception(type(exception), exception, exception.__traceback__)
                        ).rstrip()
                    )
                else:
                    log(traceback.format_exc().rstrip())
        else:
            log(f"    {message}")

    @staticmethod
    def is_fatal_error(error_type):
        """Check if an error type should stop execution"""
        return error_type in ["authentication", "canvas_error", "authorization"]


# Add counters for tracking successful extractions
class ExtractionStats:
    def __init__(self):
        self.assignments_found = 0
        self.submissions_found = 0
        self.announcements_found = 0
        self.discussions_found = 0
        self.pages_found = 0
        self.modules_found = 0
        self.module_items_found = 0
        self.files_downloaded = 0
        self.attachments_downloaded = 0
        self.html_pages_downloaded = 0
        self.json_files_created = 0
        self.student_limitation_warnings = 0
        self.error_count = 0

    def summary(self, dl_location, singlefile_enabled=False):
        summary_text = f"""
Data Extraction Summary:
  • {self.assignments_found} assignments found
  • {self.submissions_found} submissions found (your own)
  • {self.announcements_found} announcements found
  • {self.discussions_found} discussions found
  • {self.pages_found} pages found
  • {self.modules_found} modules found
  • {self.module_items_found} module items found

Files Downloaded:
  • {self.files_downloaded} course files downloaded
  • {self.attachments_downloaded} assignment attachments downloaded"""

        if singlefile_enabled:
            summary_text += f"\n  • {self.html_pages_downloaded} HTML pages captured"

        summary_text += f"""

Data Exports Created:
  • {self.json_files_created} JSON data files created
  • Individual course data: {dl_location}/[Term]/[Course]/[Course].json
  • Combined data: {dl_location}/all_output.json

Student Account Limitations: {self.student_limitation_warnings} (expected)
Errors Encountered: {self.error_count}
"""
        return summary_text


# Global stats tracker
extraction_stats = ExtractionStats()


def _countError(error_type):
    if error_type == "student_limitation":
        extraction_stats.student_limitation_warnings += 1
    elif error_type != "not_found":
        extraction_stats.error_count += 1


def _collectResults(results, operation_description):
    """Return the successful results of asyncio.gather(..., return_exceptions=True); log and count the failures."""
    values = []
    for result in results:
        if isinstance(result, Exception):
            error_type, message = CanvasErrorHandler.handle_canvas_exception(result, operation_description)
            CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose, exception=result)
            _countError(error_type)
        elif isinstance(result, BaseException):
            raise result
        else:
            values.append(result)
    return values


def _load_credentials(path: str) -> dict:
    """Return the YAML configuration as a dict, or an empty dict if the file is missing."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.full_load(f) or {}
    except FileNotFoundError:
        return {}


def _student_enrollments_only(config: dict) -> bool:
    """Return the student-only course setting, validating that it is a YAML boolean."""
    value = config.get("STUDENT_ENROLLMENTS_ONLY", False)
    if not isinstance(value, bool):
        raise ValueError("STUDENT_ENROLLMENTS_ONLY must be true or false")
    return value


async def _get_courses_to_export(canvas, student_enrollments_only: bool):
    """Return active and completed course lists, optionally limited to student enrollments."""
    course_query = {"include[]": "term"}
    if student_enrollments_only:
        course_query["enrollment_type"] = "student"

    return await asyncio.gather(
        *(canvas.getAll("courses", enrollment_state=state, **course_query) for state in ("active", "completed"))
    )


# Placeholder globals – will be overwritten in __main__ once we have parsed CLI args.
API_URL = ""
# Canvas user ID of the authenticated user (set by exportAllCourses() after the credentials check)
USER_ID = 0
API_KEY = ""
COOKIES_PATH = ""
# CanvasClient shared by all export functions (set by exportAllCourses())
canvas = None
# The "own submission only" note is printed once per run
own_submission_note_shown = False

# Directory in which to download course information to (will be created if not
# present)
DL_LOCATION = "./output"
# List of Course IDs that should be skipped
COURSES_TO_SKIP = []

DATE_TEMPLATE = "%B %d, %Y %I:%M %p"

# Max PATH length is 260 characters on Windows. 70 is just an estimate for a reasonable max folder name to prevent the chance of reaching the limit
# Applies to modules, assignments, announcements, and discussions
# If a folder exceeds this limit, a "-" will be added to the end to indicate it was shortened ("..." not valid)
MAX_FOLDER_NAME_SIZE = 70

# Global flag to stop HTML downloads if cookies are invalid
stop_html_downloads = False


class moduleItemView:
    id = 0

    title = ""
    content_type = ""

    url = ""
    external_url = ""


class moduleView:
    id = 0

    name = ""
    items = []

    def __init__(self):
        self.items = []


class pageView:
    id = 0

    title = ""
    body = ""
    created_date = ""
    last_updated_date = ""


class topicReplyView:
    id = 0

    author = ""
    posted_date = ""
    body = ""


class topicEntryView:
    id = 0

    author = ""
    posted_date = ""
    body = ""
    topic_replies = []

    def __init__(self):
        self.topic_replies = []


class discussionView:
    id = 0

    title = ""
    author = ""
    posted_date = ""
    body = ""
    topic_entries = []

    url = ""
    amount_pages = 0

    def __init__(self):
        self.topic_entries = []


class submissionView:
    id = 0

    attachments = []
    grade = ""
    raw_score = ""
    submission_comments = ""
    total_possible_points = ""
    attempt = 0
    user_id = "no-id"

    preview_url = ""
    ext_url = ""

    def __init__(self):
        self.attachments = []


class attachmentView:
    id = 0

    filename = ""
    url = ""


class assignmentView:
    id = 0

    title = ""
    description = ""
    assigned_date = ""
    due_date = ""
    submissions = []

    html_url = ""
    ext_url = ""
    updated_url = ""

    def __init__(self):
        self.submissions = []


class courseView:
    course_id = 0

    term = ""
    course_code = ""
    name = ""
    assignments = []
    announcements = []
    discussions = []
    modules = []

    def __init__(self):
        self.assignments = []
        self.announcements = []
        self.discussions = []
        self.modules = []


def makeValidFilename(input_str):
    if not input_str:
        return input_str

    # Normalize Unicode and whitespace
    input_str = unicodedata.normalize("NFKC", input_str)
    input_str = input_str.replace("\u00a0", " ")  # NBSP to space
    input_str = re.sub(r"\s+", " ", input_str)

    # Remove invalid characters
    valid_chars = "-_.() %s%s" % (string.ascii_letters, string.digits)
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
    valid_chars = "-_.()/ %s%s" % (string.ascii_letters, string.digits)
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


async def findCourseModules(course, course_view):
    modules_dir = os.path.join(DL_LOCATION, course_view.term, course_view.course_code, "modules")

    # Create modules directory if not present
    if not os.path.exists(modules_dir):
        os.makedirs(modules_dir)

    try:
        modules_list = await canvas.getAll(f"courses/{course.id}/modules")
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "module processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
        extraction_stats.error_count += 1
        return []

    if not modules_list:
        log("    No modules found in this course")
    else:
        log(f"    Found {len(modules_list)} modules")

    results = await asyncio.gather(
        *(getModuleView(course, module, modules_dir) for module in modules_list),
        return_exceptions=True,
    )
    return _collectResults(results, "module processing")


async def getModuleView(course, module, modules_dir):
    module_view = moduleView()

    # ID
    module_view.id = module.id if hasattr(module, "id") else 0

    # Name
    module_view.name = str(module.name) if hasattr(module, "name") else ""
    log(f"      Processing module: {module_view.name}")

    try:
        # Get module items
        module_items_list = await canvas.getAll(f"courses/{course.id}/modules/{module.id}/items")

        if module_items_list:
            log(f"        Found {len(module_items_list)} items")

        module_view.items = await asyncio.gather(
            *(getModuleItemView(course, module, module_item, modules_dir) for module_item in module_items_list)
        )
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "module item processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
        extraction_stats.error_count += 1

    extraction_stats.modules_found += 1
    return module_view


async def getModuleItemView(course, module, module_item, modules_dir):
    module_item_view = moduleItemView()

    # ID
    module_item_view.id = module_item.id if hasattr(module_item, "id") else 0

    # Title
    module_item_view.title = str(module_item.title) if hasattr(module_item, "title") else ""
    # Type
    module_item_view.content_type = str(module_item.type) if hasattr(module_item, "type") else ""

    # URL
    module_item_view.url = str(module_item.html_url) if hasattr(module_item, "html_url") else ""
    # External URL
    module_item_view.external_url = str(module_item.external_url) if hasattr(module_item, "external_url") else ""

    if module_item_view.content_type == "File":
        # If problems arise due to long pathnames, changing module.name to module.id might help
        # A change would also have to be made in downloadCourseModulePages(api_url, course_view, cookies_path)
        module_name = makeValidFilename(str(module.name))
        module_name = shortenFileName(module_name, len(module_name) - MAX_FOLDER_NAME_SIZE)
        module_dir = os.path.join(modules_dir, module_name, "files")

        try:
            # Create directory for current module if not present
            if not os.path.exists(module_dir):
                os.makedirs(module_dir)

            # Get the file object
            module_file = await canvas.get(f"courses/{course.id}/files/{module_item.content_id}")

            # Create path for module file download
            module_file_path = os.path.join(module_dir, makeValidFilename(str(module_file.display_name)))

            # Download file if it doesn't already exist
            if claimDownloadPath(module_file_path):
                await canvas.download(module_file.url, module_file_path)
                extraction_stats.files_downloaded += 1
                log(f"        Downloaded: {module_file.display_name}")
            else:
                log(f"        File already exists: {module_file.display_name}")
        except Exception as e:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "module file download")
            _countError(error_type)
            CanvasErrorHandler.log_error(error_type, message)

    extraction_stats.module_items_found += 1
    return module_item_view


async def downloadCourseFiles(course, course_view):
    # file full_name starts with "course files"
    dl_dir = os.path.join(DL_LOCATION, course_view.term, course_view.course_code)

    # Create directory if not present
    if not os.path.exists(dl_dir):
        os.makedirs(dl_dir)

    try:
        files_list = await canvas.getAll(f"courses/{course.id}/files")
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "course file download")
        if error_type == "student_limitation":
            extraction_stats.student_limitation_warnings += 1
        else:
            extraction_stats.error_count += 1
        CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
        return

    # Many files share a folder; look each folder up once.
    folders = {}

    def getFolder(folder_id):
        if folder_id not in folders:
            folders[folder_id] = asyncio.ensure_future(canvas.get(f"courses/{course.id}/folders/{folder_id}"))
        return folders[folder_id]

    await asyncio.gather(*(downloadCourseFile(file, dl_dir, getFolder) for file in files_list))


async def downloadCourseFile(file, dl_dir, getFolder):
    try:
        file_folder = await getFolder(file.folder_id)

        folder_dl_dir = os.path.join(dl_dir, makeValidFolderPath(file_folder.full_name))

        if not os.path.exists(folder_dl_dir):
            os.makedirs(folder_dl_dir)

        dl_path = os.path.join(folder_dl_dir, makeValidFilename(str(file.display_name)))

        log(f"    Downloading: {file.display_name}...")
        if claimDownloadPath(dl_path):
            await canvas.download(file.url, dl_path)
            extraction_stats.files_downloaded += 1
            log(f"      ✓ Saved: {file.display_name}")
        else:
            log(f"      ✓ Already exists: {file.display_name}")
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, f"file download for {file.display_name}")
        CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
        extraction_stats.error_count += 1


async def download_submission_attachments(course, course_view):
    course_dir = os.path.join(DL_LOCATION, course_view.term, course_view.course_code)

    # Create directory if not present
    if not os.path.exists(course_dir):
        os.makedirs(course_dir)

    downloads = []
    for assignment in course_view.assignments:
        for submission in assignment.submissions:
            assignment_title = makeValidFilename(str(assignment.title))
            assignment_title = shortenFileName(assignment_title, len(assignment_title) - MAX_FOLDER_NAME_SIZE)
            attachment_dir = os.path.join(course_dir, "assignments", assignment_title)
            if len(assignment.submissions) != 1:
                attachment_dir = os.path.join(attachment_dir, str(submission.user_id))
            if (not os.path.exists(attachment_dir)) and (submission.attachments):
                os.makedirs(attachment_dir)
            for attachment in submission.attachments:
                filepath = os.path.join(
                    attachment_dir, makeValidFilename(str(attachment.id) + "_" + attachment.filename)
                )
                downloads.append(downloadSubmissionAttachment(attachment, filepath))

    await asyncio.gather(*downloads)


async def downloadSubmissionAttachment(attachment, filepath):
    log(f"    Downloading attachment: {attachment.filename}...")
    if claimDownloadPath(filepath):
        try:
            await canvas.download(attachment.url, filepath)
            extraction_stats.attachments_downloaded += 1
            log(f"      ✓ Saved: {attachment.filename}")
        except Exception as e:
            log(f"      ❌ Failed to download {attachment.filename}: {e}")
            extraction_stats.error_count += 1
    else:
        log(f"      ✓ Already exists: {attachment.filename}")


async def getCoursePageUrls(course):
    page_urls = []

    try:
        # Get all pages
        pages = await canvas.getAll(f"courses/{course.id}/pages")

        for page in pages:
            if hasattr(page, "url"):
                page_urls.append(str(page.url))
    except Exception as e:
        error_msg = str(e)
        if "Not Found" not in error_msg:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "page URL retrieval")
            CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
            if error_type != "student_limitation":
                extraction_stats.error_count += 1
            else:
                extraction_stats.student_limitation_warnings += 1

    return page_urls


async def findCoursePages(course):
    # Get all page URLs
    page_urls = await getCoursePageUrls(course)

    results = await asyncio.gather(*(getPageView(course, url) for url in page_urls), return_exceptions=True)
    return _collectResults(results, "page download")


async def getPageView(course, url):
    page = await canvas.get(f"courses/{course.id}/pages/{url}")

    page_view = pageView()

    # ID
    # Canvas calls a page's ID "page_id"
    page_view.id = getattr(page, "page_id", getattr(page, "id", 0))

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

    extraction_stats.pages_found += 1
    return page_view


async def findCourseAssignments(course):
    try:
        # Get all assignments
        assignments_list = await canvas.getAll(f"courses/{course.id}/assignments")
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "course assignments processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
        extraction_stats.error_count += 1
        return []

    results = await asyncio.gather(
        *(getAssignmentView(course, assignment) for assignment in assignments_list),
        return_exceptions=True,
    )
    return _collectResults(results, "course assignments processing")


async def getAssignmentView(course, assignment):
    global own_submission_note_shown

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

    submissions_path = f"courses/{course.id}/assignments/{assignment.id}/submissions"
    try:
        try:  # Download all submissions for entire class
            submissions = await canvas.getAll(submissions_path, factory=_submissionObject)
        except (Unauthorized, Forbidden) as e:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "class submission download")
            if error_type == "student_limitation":
                extraction_stats.student_limitation_warnings += 1
                if not own_submission_note_shown:
                    own_submission_note_shown = True
                    log(
                        f"    Note: Not authorized to download every student's assignment submission. Downloading submission for user {USER_ID} only."
                    )
            else:
                CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
                extraction_stats.error_count += 1

            # Download submission for this user only
            submissions = [await canvas.get(f"{submissions_path}/self", factory=_submissionObject)]
        submissions[0]  # throw error if no submissions found at all but without error
    except (ResourceDoesNotExist, NameError, IndexError) as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "submission retrieval")
        CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
        extraction_stats.error_count += 1
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "submission retrieval")
        CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
        extraction_stats.error_count += 1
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
                    sub_view.attachments.append(attach_view)
                assignment_view.submissions.append(sub_view)
                extraction_stats.submissions_found += 1
        except Exception as e:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "submission processing")
            CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
            extraction_stats.error_count += 1

    extraction_stats.assignments_found += 1
    return assignment_view


async def findCourseAnnouncements(course):
    try:
        announcements = await canvas.getAll(f"courses/{course.id}/discussion_topics", only_announcements="true")
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "announcement processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
        extraction_stats.error_count += 1
        return []

    results = await asyncio.gather(
        *(getDiscussionView(course, announcement) for announcement in announcements),
        return_exceptions=True,
    )
    announcement_views = _collectResults(results, "announcement processing")
    extraction_stats.announcements_found += len(announcement_views)
    return announcement_views


async def getDiscussionView(course, discussion_topic):
    # Create discussion view
    discussion_view = discussionView()

    # ID
    discussion_view.id = discussion_topic.id if hasattr(discussion_topic, "id") else 0

    # Title
    discussion_view.title = str(discussion_topic.title) if hasattr(discussion_topic, "title") else ""
    # Author
    discussion_view.author = str(discussion_topic.user_name) if hasattr(discussion_topic, "user_name") else ""
    # Posted date
    try:
        discussion_view.posted_date = (
            dateutil.parser.parse(discussion_topic.created_at).strftime("%B %d, %Y %I:%M %p")
            if hasattr(discussion_topic, "created_at") and discussion_topic.created_at
            else ""
        )
    except (ValueError, TypeError):
        discussion_view.posted_date = ""
    # Body
    discussion_view.body = str(discussion_topic.message) if hasattr(discussion_topic, "message") else ""

    # URL
    discussion_view.url = str(discussion_topic.html_url) if hasattr(discussion_topic, "html_url") else ""

    # Keeps track of how many topic_entries there are.
    topic_entries_counter = 0

    # Topic entries
    if hasattr(discussion_topic, "discussion_subentry_count") and discussion_topic.discussion_subentry_count > 0:
        entries_path = f"courses/{course.id}/discussion_topics/{discussion_topic.id}/entries"
        try:
            discussion_topic_entries = await canvas.getAll(entries_path)
            topic_entries_counter = len(discussion_topic_entries)

            discussion_view.topic_entries = await asyncio.gather(
                *(getTopicEntryView(entries_path, topic_entry) for topic_entry in discussion_topic_entries)
            )
        except Exception as e:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "discussion topic entry processing")
            CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
            _countError(error_type)

    # Amount of pages
    discussion_view.amount_pages = (
        int(topic_entries_counter / 50) + 1
    )  # Typically 50 topic entries are stored on a page before it creates another page.

    return discussion_view


async def getTopicEntryView(entries_path, topic_entry):
    # Create new discussion view for the topic_entry
    topic_entry_view = topicEntryView()

    # ID
    topic_entry_view.id = topic_entry.id if hasattr(topic_entry, "id") else 0
    # Author
    topic_entry_view.author = str(topic_entry.user_name) if hasattr(topic_entry, "user_name") else ""
    # Posted date
    try:
        topic_entry_view.posted_date = (
            dateutil.parser.parse(topic_entry.created_at).strftime("%B %d, %Y %I:%M %p")
            if hasattr(topic_entry, "created_at") and topic_entry.created_at
            else ""
        )
    except (ValueError, TypeError):
        topic_entry_view.posted_date = ""
    # Body
    topic_entry_view.body = str(topic_entry.message) if hasattr(topic_entry, "message") else ""

    try:
        # Get this topic's replies
        topic_entry_replies = await canvas.getAll(f"{entries_path}/{topic_entry.id}/replies")

        for topic_reply in topic_entry_replies:
            # Create new topic reply view
            topic_reply_view = topicReplyView()

            # ID
            topic_reply_view.id = topic_reply.id if hasattr(topic_reply, "id") else 0

            # Author
            topic_reply_view.author = str(topic_reply.user_name) if hasattr(topic_reply, "user_name") else ""
            # Posted Date
            try:
                topic_reply_view.posted_date = (
                    dateutil.parser.parse(topic_reply.created_at).strftime("%B %d, %Y %I:%M %p")
                    if hasattr(topic_reply, "created_at") and topic_reply.created_at
                    else ""
                )
            except (ValueError, TypeError):
                topic_reply_view.posted_date = ""
            # Body
            topic_reply_view.body = str(topic_reply.message) if hasattr(topic_reply, "message") else ""

            topic_entry_view.topic_replies.append(topic_reply_view)
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "discussion topic reply processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
        _countError(error_type)

    return topic_entry_view


async def findCourseDiscussions(course):
    try:
        discussion_topics = await canvas.getAll(f"courses/{course.id}/discussion_topics")
    except Exception as e:
        error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "discussion processing")
        CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)
        extraction_stats.error_count += 1
        return []

    results = await asyncio.gather(
        *(getDiscussionView(course, discussion_topic) for discussion_topic in discussion_topics),
        return_exceptions=True,
    )
    discussion_views = _collectResults(results, "discussion processing")
    extraction_stats.discussions_found += len(discussion_views)
    return discussion_views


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

    course_output_dir = os.path.join(DL_LOCATION, course_view.term, course_view.course_code)

    # Create directory if not present
    if not os.path.exists(course_output_dir):
        os.makedirs(course_output_dir)

    course_output_path = os.path.join(course_output_dir, course_view.course_code + ".json")

    log(f"    Exporting JSON data for {course_view.course_code}...")
    with open(course_output_path, "w") as out_file:
        out_file.write(json_str)

    extraction_stats.json_files_created += 1
    log(f"      ✓ Data saved to: {course_output_path}")


def _download_page_if_not_exists(url, output_path, cookies_path, additional_args=(), verbose=False):
    """
    Downloads a single HTML page if it doesn't exist, updating stats.
    Returns True if downloaded, False otherwise.
    """
    global stop_html_downloads
    if stop_html_downloads:
        return False

    filename = os.path.basename(output_path)
    print(f"    Downloading: {filename}...")

    if not os.path.exists(output_path):
        output_dir = os.path.dirname(output_path)
        os.makedirs(output_dir, exist_ok=True)

        try:
            download_page(url, cookies_path, output_dir, filename, additional_args, verbose)
            extraction_stats.html_pages_downloaded += 1
            print(f"      ✓ Saved: {filename}")
            return True
        except Exception as e:
            print(f"      ❌ Failed: {e}")
            extraction_stats.error_count += 1
            if "Authentication failed" in str(e):
                print("      Stopping all subsequent HTML downloads.")
                stop_html_downloads = True
            return False
    else:
        print(f"      ✓ Already exists: {filename}")
        return True  # Return True because the file exists, which is a success condition for the caller


def downloadCourseHTML(api_url, cookies_path, verbose=False):
    if not cookies_path or stop_html_downloads:
        return 0

    course_list_path = os.path.join(DL_LOCATION, "course_list.html")
    url = f"{api_url}/courses/"

    if _download_page_if_not_exists(url, course_list_path, cookies_path, verbose=verbose):
        return 1
    return 0


def downloadCourseHomePageHTML(api_url, course_view, cookies_path, verbose=False):
    if not cookies_path or stop_html_downloads:
        return 0

    dl_dir = os.path.join(DL_LOCATION, course_view.term, course_view.course_code)
    homepage_path = os.path.join(dl_dir, "homepage.html")
    url = f"{api_url}/courses/{course_view.course_id}"

    if _download_page_if_not_exists(url, homepage_path, cookies_path, verbose=verbose):
        return 1
    return 0


def downloadCourseGradesHTML(api_url, course_view, cookies_path, verbose=False):
    if not cookies_path or stop_html_downloads:
        return 0

    dl_dir = os.path.join(DL_LOCATION, course_view.term, course_view.course_code)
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
    if not cookies_path or not course_view.assignments or stop_html_downloads:
        return pages_saved

    base_assign_dir = os.path.join(DL_LOCATION, course_view.term, course_view.course_code, "assignments")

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
    if not cookies_path or not course_view.modules or stop_html_downloads:
        return pages_saved

    modules_dir = os.path.join(DL_LOCATION, course_view.term, course_view.course_code, "modules")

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
    if not cookies_path or not course_view.announcements or stop_html_downloads:
        return pages_saved

    base_announce_dir = os.path.join(DL_LOCATION, course_view.term, course_view.course_code, "announcements")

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
    if not cookies_path or not course_view.discussions or stop_html_downloads:
        return pages_saved

    base_discussion_dir = os.path.join(DL_LOCATION, course_view.term, course_view.course_code, "discussions")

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


async def exportAllCourses(student_enrollments_only=False):
    """Check the credentials, then export every course concurrently. Returns course views in course-list order."""
    global canvas, USER_ID

    auth_description = "API key" if API_KEY else f"browser cookies from {COOKIES_PATH}"
    print(f"\nConnecting to Canvas using {auth_description}…\n")

    async with CanvasClient(API_URL, args.concurrency, api_key=API_KEY, cookies_path=COOKIES_PATH) as canvas:
        # Test the connection and credentials
        try:
            user = await canvas.get("users/self")
            print(f"Successfully authenticated as: {user.name} (ID: {user.id})")
            if USER_ID and user.id != USER_ID:
                print(f"Warning: Authenticated user ID ({user.id}) does not match configured USER_ID ({USER_ID})")
            USER_ID = user.id
        except Exception as e:
            error_type, message = CanvasErrorHandler.handle_canvas_exception(e, "Canvas authentication")
            if CanvasErrorHandler.is_fatal_error(error_type):
                print(f"FATAL: {message}")
                sys.exit(1)
            else:
                CanvasErrorHandler.log_error(error_type, message, verbose=args.verbose)

        print(f"Creating output directory: {DL_LOCATION}\n")
        os.makedirs(DL_LOCATION, exist_ok=True)

        print("Getting list of all courses\n")
        if student_enrollments_only:
            print("  Filtering to courses with a student enrollment\n")
        courses_list = await _get_courses_to_export(canvas, student_enrollments_only)

        skip = set(COURSES_TO_SKIP)
        courses = [
            course
            for courses in courses_list
            for course in courses
            if not (course.id in skip or not hasattr(course, "name") or not hasattr(course, "term"))
        ]

        print(f"Exporting {len(courses)} courses concurrently (at most {args.concurrency} Canvas requests in flight)\n")
        return await asyncio.gather(*(exportCourse(course) for course in courses))


if __name__ == "__main__":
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
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose output for debugging.")
    parser.add_argument("--version", action="version", version="Canvas Student Data Export Tool 1.0")

    args = parser.parse_args()
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")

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
    if args.singlefile:
        print("Note: --singlefile is enabled. Please ensure your browser cookies")
        print("      are fresh by logging into Canvas and then re-exporting")
        print("      them using the chrome extension right before running this script.\n")
        input("Press Enter to continue...")
        if creds.get("API_KEY") and not creds.get("COOKIES_PATH"):
            missing.append("COOKIES_PATH")

    if missing:
        print(f"Error: {args.config} is missing required field(s): {', '.join(missing)}.")
        print("Copy credentials.yml.example to credentials.yml and fill it in.")
        sys.exit(1)

    # Populate globals expected throughout the script
    API_URL = creds["API_URL"].strip().rstrip("/")
    API_KEY = str(creds.get("API_KEY") or "").strip()  # Remove leading/trailing whitespace which is a common issue
    COOKIES_PATH = creds.get("COOKIES_PATH") or ""
    # Optional: only used to warn when the credentials belong to a different user
    USER_ID = creds.get("USER_ID", 0)
    COURSES_TO_SKIP = creds.get("COURSES_TO_SKIP", [])

    if COOKIES_PATH and (not API_KEY or args.singlefile) and not os.path.exists(COOKIES_PATH):
        print(f"Error: cookies file not found: {COOKIES_PATH}")
        sys.exit(1)

    try:
        student_enrollments_only = _student_enrollments_only(creds)
    except ValueError as e:
        print(f"Error: {e}.")
        sys.exit(1)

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

    # Update output directory
    DL_LOCATION = args.output

    all_courses_views = asyncio.run(exportAllCourses(student_enrollments_only))

    # SingleFile drives a real browser per page, so snapshots run one at a time
    # after the concurrent API export.
    if args.singlefile:
        print("Capturing HTML snapshots with SingleFile\n")
        print("  Downloading course list page")
        downloadCourseHTML(API_URL, COOKIES_PATH, verbose=args.verbose)

        for course_view in all_courses_views:
            html_pages_saved_in_course = 0
            print(f"Working on: {course_view.term}: {course_view.name}")

            print("  Downloading course home page")
            html_pages_saved_in_course += downloadCourseHomePageHTML(
                API_URL, course_view, COOKIES_PATH, verbose=args.verbose
            )

            print("  Downloading course grades")
            html_pages_saved_in_course += downloadCourseGradesHTML(
                API_URL, course_view, COOKIES_PATH, verbose=args.verbose
            )

            print("  Downloading assignment pages")
            html_pages_saved_in_course += downloadAssignmentPages(
                API_URL, course_view, COOKIES_PATH, verbose=args.verbose
            )

            print("  Downloading course module pages")
            html_pages_saved_in_course += downloadCourseModulePages(
                API_URL, course_view, COOKIES_PATH, verbose=args.verbose
            )

            print("  Downloading course announcements pages")
            html_pages_saved_in_course += downloadCourseAnnouncementPages(
                API_URL, course_view, COOKIES_PATH, verbose=args.verbose
            )

            print("  Downloading course discussion pages")
            html_pages_saved_in_course += downloadCourseDiscussionPages(
                API_URL, course_view, COOKIES_PATH, verbose=args.verbose
            )

            print(f"    • {html_pages_saved_in_course} HTML snapshots saved\n")

    print("Exporting data from all courses combined as one file: all_output.json")
    json_str = jsonpickle.encode(all_courses_views, unpicklable=False, indent=4)

    all_output_path = os.path.join(DL_LOCATION, "all_output.json")

    with open(all_output_path, "w") as out_file:
        out_file.write(json_str)

    extraction_stats.json_files_created += 1
    print(f"Combined JSON data exported to: {all_output_path}")

    print("\nProcess complete. All canvas data exported!")
    print(extraction_stats.summary(DL_LOCATION, singlefile_enabled=args.singlefile))
