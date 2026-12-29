"""Async Canvas REST client and its errors."""

import asyncio
import http.cookiejar
import json
import os
import random
from types import SimpleNamespace

import httpx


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

    async def _request(self, url, params=None, save_to=None, check=True):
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
        if check:
            self._raiseForStatus(response)
        return response

    @staticmethod
    def json(response):
        # Canvas prefixes JSON with "while(1);" for cookie-authenticated requests unless
        # the request asks for application/json (which this client always does). Strip
        # it anyway in case a server or proxy ignores the Accept header.
        text = response.text
        if text.startswith("while(1);"):
            text = text[len("while(1);") :]
        return json.loads(text)

    async def fetch(self, path, **params):
        """GET a path and return the raw response, without raising for an error status."""
        return await self._request(path, params, check=False)

    async def get(self, path, factory=_canvasObject, **params):
        """GET a single API object."""
        response = await self._request(path, params)
        return factory(self.json(response))

    async def getAll(self, path, factory=_canvasObject, **params):
        """GET every page of a paginated API list, following the Link: rel="next" headers."""
        items = []
        url, params = path, {"per_page": 100, **params}
        while url:
            response = await self._request(url, params)
            items.extend(factory(item) for item in self.json(response))
            url, params = response.links.get("next", {}).get("url"), None
        return items

    async def download(self, url, path):
        """Download an absolute URL (e.g. a file's `url`) to path."""
        await self._request(url, save_to=path)
