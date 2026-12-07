import asyncio

import pytest

from canvas_export import state
from canvas_export.client import CanvasClient
from canvas_export.config import _normalize_api_url
from canvas_export.startup import StartupError, checkConnection, openClient
from tests.fake_canvas import FakeCanvas, Response, json_response


@pytest.fixture
def server():
    fake = FakeCanvas().start()
    yield fake
    fake.stop()


def check(api_url, api_key="token-123", cookies_path=""):
    state.reset(api_url=api_url, api_key=api_key, cookies_path=cookies_path)

    async def go():
        async with CanvasClient(api_url, 2, api_key=api_key, cookies_path=cookies_path) as client:
            return await checkConnection(client)

    try:
        return asyncio.run(go())
    finally:
        state.reset()


def test_returns_the_user(server):
    server.add_json("/api/v1/users/self", {"id": 7, "name": "Test Student"})

    user, notes = check(server.base_url)

    assert (user.id, user.name) == (7, "Test Student")
    assert notes == []


def test_not_found_is_fatal_and_points_at_api_url(server):
    # A wrong API_URL (#45): the check used to log "Skipping" and carry on.
    server.add("/api/v1/users/self", Response(404, "Not Found"))

    with pytest.raises(StartupError, match="yourschool.instructure.com"):
        check(server.base_url)


@pytest.mark.parametrize("status", [401, 403])
def test_rejected_api_key_is_fatal(server, status):
    server.add("/api/v1/users/self", Response(status, '{"errors":[{"message":"Invalid access token."}]}'))

    with pytest.raises(StartupError, match=f"rejected your API key \\(HTTP {status}\\).*New Access Token"):
        check(server.base_url)


def test_rejected_cookies_say_to_export_them_again(server, tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    server.add("/api/v1/users/self", Response(401, '{"status":"unauthenticated"}'))

    with pytest.raises(StartupError, match="rejected your browser cookies.*export your cookies again"):
        check(server.base_url, api_key="", cookies_path=str(cookies))


def test_a_page_that_is_not_canvas_is_fatal(server):
    server.add("/api/v1/users/self", Response(200, "<html>Welcome</html>", {"Content-Type": "text/html"}))

    with pytest.raises(StartupError, match="did not answer like Canvas \\(got text/html\\)"):
        check(server.base_url)


def test_redirect_to_another_host_names_that_host(server):
    # A school address that redirects to *.instructure.com drops the token on the way (#45).
    canvas = FakeCanvas(host="localhost").start()
    try:
        canvas.add("/api/v1/users/self", Response(401, '{"errors":[]}', {"WWW-Authenticate": "Bearer"}))
        server.add("/api/v1/users/self", Response(301, "", {"Location": canvas.url("/api/v1/users/self")}))

        with pytest.raises(StartupError, match=f"redirected to localhost.*set API_URL to {canvas.base_url}"):
            check(server.base_url)
    finally:
        canvas.stop()


def test_redirect_that_still_works_is_a_warning(server):
    canvas = FakeCanvas(host="localhost").start()
    try:
        canvas.add_json("/api/v1/users/self", {"id": 7, "name": "Test Student"})
        server.add("/api/v1/users/self", Response(301, "", {"Location": canvas.url("/api/v1/users/self")}))

        user, notes = check(server.base_url)

        assert user.id == 7
        assert notes == [
            f"Requests to 127.0.0.1 are redirected to localhost. "
            f"If that is your school's Canvas address, set API_URL to {canvas.base_url}."
        ]
    finally:
        canvas.stop()


def test_connection_error_is_fatal(monkeypatch):
    unused = FakeCanvas().start()
    base_url = unused.base_url
    unused.stop()

    async def no_sleep(*args):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    with pytest.raises(StartupError, match="Could not connect"):
        check(base_url)


def test_server_errors_say_to_try_later(server, monkeypatch):
    async def no_sleep(*args):
        pass

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    server.add("/api/v1/users/self", json_response({}, status=503))

    with pytest.raises(StartupError, match="HTTP 503.*Try again"):
        check(server.base_url)


@pytest.mark.parametrize(
    "given, expected, note_count",
    [
        ("https://school.instructure.com", "https://school.instructure.com", 0),
        ("  https://school.instructure.com/ ", "https://school.instructure.com", 0),
        ("https://school.instructure.com/api/v1/", "https://school.instructure.com", 1),
        ("school.instructure.com", "https://school.instructure.com", 1),
        ("school.instructure.com/api/v1", "https://school.instructure.com", 2),
    ],
)
def test_api_url_is_normalized(given, expected, note_count):
    url, notes = _normalize_api_url(given)

    assert url == expected
    assert len(notes) == note_count


def test_unreadable_cookies_file_is_fatal(tmp_path):
    cookies = tmp_path / "cookies.json"
    cookies.write_text('[{"name": "canvas_session"}]', encoding="utf-8")  # JSON export, not cookies.txt
    state.reset(api_url="https://school.instructure.com", cookies_path=str(cookies))
    try:
        with pytest.raises(StartupError, match="Could not read the cookies file.*cookies.txt format"):
            openClient()
    finally:
        state.reset()
