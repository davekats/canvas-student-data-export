"""The check run before an export: is API_URL a Canvas site, and do the credentials work?"""

import http.cookiejar
from types import SimpleNamespace

import httpx

from canvas_export.client import CanvasClient
from canvas_export.state import run

API_URL_EXAMPLE = "https://yourschool.instructure.com"
CHECK_API_URL = f"Check that API_URL is your school's Canvas address, e.g. {API_URL_EXAMPLE}"


class StartupError(Exception):
    """A problem that stops the export before it starts. The message says how to fix it."""


def _credentialAdvice():
    if run.api_key:
        return (
            "Check API_KEY in your credentials file, or create a new token in Canvas under "
            "Account > Settings > New Access Token."
        )
    return f"Log in to Canvas in your browser, export your cookies again, and save them to {run.cookies_path}."


def openClient():
    """Create this run's Canvas client, or raise StartupError if the cookies file can't be read."""
    try:
        return CanvasClient(run.api_url, run.concurrency, api_key=run.api_key, cookies_path=run.cookies_path)
    except (http.cookiejar.LoadError, OSError) as e:
        raise StartupError(
            f"Could not read the cookies file {run.cookies_path} ({e}). "
            "Export your Canvas cookies again in the Netscape cookies.txt format."
        ) from e


async def checkConnection(client):
    """Fetch the logged-in user, or raise StartupError saying what to fix.

    Returns (user, notes), where notes are warnings that don't stop the export.
    """
    try:
        response = await client.fetch("users/self")
    except httpx.TransportError as e:
        raise StartupError(
            f"Could not connect to {run.api_url} ({type(e).__name__}: {e}). Check API_URL and your internet connection."
        ) from e

    requested_host = httpx.URL(run.api_url).host
    final_url = response.url
    final_site = str(final_url.copy_with(raw_path=b"", query=None, fragment=None)).rstrip("/")
    redirected = final_url.host != requested_host
    redirect_hint = (
        f"Requests to {requested_host} are redirected to {final_url.host}. "
        f"If that is your school's Canvas address, set API_URL to {final_site}."
    )

    code = response.status_code
    if code == 429 or (code == 403 and "Rate Limit Exceeded" in response.text) or code >= 500:
        raise StartupError(f"Canvas answered HTTP {code} when checking your login. Try again in a few minutes.")
    if code in (401, 403):
        what = "API key" if run.api_key else "browser cookies"
        # A cross-host redirect drops the token and the cookies, so it is the likely cause.
        advice = redirect_hint if redirected else _credentialAdvice()
        raise StartupError(f"Canvas rejected your {what} (HTTP {code}). {advice}")
    if code == 404:
        raise StartupError(
            f"{run.api_url} has no Canvas API (HTTP 404 for {final_url}). "
            + (redirect_hint if redirected else CHECK_API_URL)
        )
    if code >= 400:
        raise StartupError(f"Canvas answered HTTP {code} when checking your login. {CHECK_API_URL}")

    try:
        data = client.json(response)
    except ValueError:
        data = None
    if not isinstance(data, dict) or "id" not in data:
        content_type = response.headers.get("Content-Type", "unknown content").split(";")[0]
        parts = [f"{final_url} did not answer like Canvas (got {content_type})."]
        parts.append(redirect_hint if redirected else CHECK_API_URL)
        if not run.api_key:
            parts.append("If API_URL is right, your cookies may have expired: " + _credentialAdvice())
        raise StartupError(" ".join(parts))

    notes = [redirect_hint] if redirected else []
    return SimpleNamespace(**data), notes
