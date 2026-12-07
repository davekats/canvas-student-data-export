import asyncio
import os

import httpx
import pytest

from canvas_export import client as canvas_client
from tests.fake_canvas import FakeCanvas, Response, json_response


@pytest.fixture
def server():
    fake = FakeCanvas().start()
    yield fake
    fake.stop()


@pytest.fixture
def fast_sleep(monkeypatch):
    """Make retry back-off instant and record the requested delays."""
    delays = []
    real_sleep = asyncio.sleep

    async def sleep(delay, *args, **kwargs):
        delays.append(delay)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    return delays


def run(coro):
    return asyncio.run(coro)


async def _with_client(server, func, api_key="token-123", cookies_path=""):
    async with canvas_client.CanvasClient(server.base_url, 4, api_key=api_key, cookies_path=cookies_path) as client:
        return await func(client)


def test_get_sends_bearer_token_and_json_accept_header(server):
    server.add_json("/api/v1/users/self", {"id": 42, "name": "Student"})

    user = run(_with_client(server, lambda c: c.get("users/self")))

    assert (user.id, user.name) == (42, "Student")
    headers = server.requests_for("/api/v1/users/self")[0]["headers"]
    assert headers["Authorization"] == "Bearer token-123"
    assert headers["Accept"] == "application/json"


def test_cookie_auth_sends_session_cookies_and_no_authorization(server, tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text(
        "# Netscape HTTP Cookie File\n127.0.0.1\tFALSE\t/\tFALSE\t0\tcanvas_session\tsession-abc\n",
        encoding="utf-8",
    )
    server.add_json("/api/v1/users/self", {"id": 42, "name": "Student"})

    run(_with_client(server, lambda c: c.get("users/self"), api_key="", cookies_path=str(cookies)))

    headers = server.requests_for("/api/v1/users/self")[0]["headers"]
    assert "Authorization" not in headers
    assert "canvas_session=session-abc" in headers["Cookie"]
    # Without this header Canvas prefixes session-authenticated JSON with "while(1);"
    assert headers["Accept"] == "application/json"


def test_connection_errors_are_retried_then_raised(fast_sleep):
    unused = FakeCanvas().start()
    base_url = unused.base_url
    unused.stop()  # nothing listens on this port any more

    async def call():
        async with canvas_client.CanvasClient(base_url, 2, api_key="token") as client:
            await client.get("users/self")

    with pytest.raises(httpx.ConnectError):
        run(call())
    assert len(fast_sleep) == canvas_client.CanvasClient.MAX_RETRIES


def test_while1_prefix_is_stripped(server):
    server.add("/api/v1/users/self", Response(200, 'while(1);{"id": 5}', {"Content-Type": "application/json"}))
    server.add("/api/v1/courses", Response(200, 'while(1);[{"id": 1}]', {"Content-Type": "application/json"}))

    user = run(_with_client(server, lambda c: c.get("users/self")))
    courses = run(_with_client(server, lambda c: c.getAll("courses")))

    assert user.id == 5
    assert [c.id for c in courses] == [1]


def test_get_all_follows_link_header_pagination(server):
    server.add_list("/api/v1/courses", [{"id": i} for i in range(250)])

    courses = run(_with_client(server, lambda c: c.getAll("courses", enrollment_state="active")))

    assert [c.id for c in courses] == list(range(250))
    requests = server.requests_for("/api/v1/courses")
    assert len(requests) == 3
    assert all(r["query"]["enrollment_state"] == ["active"] for r in requests)


@pytest.mark.parametrize(
    "limited",
    [
        Response(429, "Too Many Requests"),
        Response(403, "403 Forbidden (Rate Limit Exceeded)"),
        Response(503, "Service Unavailable"),
        Response(502, "Bad Gateway"),
    ],
)
def test_rate_limited_and_temporary_errors_are_retried(server, fast_sleep, limited):
    server.add("/api/v1/users/self", limited, limited, json_response({"id": 1}))

    user = run(_with_client(server, lambda c: c.get("users/self")))

    assert user.id == 1
    assert len(server.requests_for("/api/v1/users/self")) == 3
    assert len(fast_sleep) == 2 and fast_sleep[1] > fast_sleep[0]


def test_rate_limit_gives_up_after_max_retries(server, fast_sleep):
    server.add("/api/v1/users/self", Response(429, "Too Many Requests"))

    with pytest.raises(canvas_client.CanvasException):
        run(_with_client(server, lambda c: c.get("users/self")))

    assert len(server.requests_for("/api/v1/users/self")) == canvas_client.CanvasClient.MAX_RETRIES + 1


@pytest.mark.parametrize(
    "response, error",
    [
        (Response(401, '{"status":"unauthenticated"}'), canvas_client.InvalidAccessToken),
        (
            Response(401, '{"errors":[]}', {"WWW-Authenticate": 'Bearer realm="canvas-lms"'}),
            canvas_client.InvalidAccessToken,
        ),
        (Response(401, '{"status":"unauthorized"}'), canvas_client.Unauthorized),
        (Response(403, '{"status":"forbidden"}'), canvas_client.Forbidden),
        (Response(404, '{"errors":[]}'), canvas_client.ResourceDoesNotExist),
        (Response(500, "Internal Server Error"), canvas_client.CanvasException),
        (Response(400, '{"errors":[]}'), canvas_client.CanvasException),
    ],
)
def test_error_statuses_raise_the_matching_exception(server, fast_sleep, response, error):
    server.add("/api/v1/thing", response)

    with pytest.raises(error):
        run(_with_client(server, lambda c: c.get("thing")))

    assert len(server.requests_for("/api/v1/thing")) == 1
    assert fast_sleep == []


def test_download_writes_the_file(server, tmp_path):
    server.add_file("/files/1/download", b"file-bytes")
    target = tmp_path / "file.pdf"

    run(_with_client(server, lambda c: c.download(server.url("/files/1/download"), str(target))))

    assert target.read_bytes() == b"file-bytes"
    assert os.listdir(tmp_path) == ["file.pdf"]


def test_failed_download_leaves_no_partial_file(server, tmp_path):
    server.add("/files/1/download", Response(500, "error"))
    target = tmp_path / "file.pdf"

    with pytest.raises(canvas_client.CanvasException):
        run(_with_client(server, lambda c: c.download(server.url("/files/1/download"), str(target))))

    assert os.listdir(tmp_path) == []


def test_redirect_to_another_host_drops_the_token(server, tmp_path):
    # Canvas file URLs redirect to a separate file host; the API token must not follow.
    files_host = FakeCanvas(host="localhost").start()
    try:
        files_host.add_file("/signed/file.pdf", b"signed-bytes")
        server.add("/files/1/download", Response(302, "", {"Location": files_host.url("/signed/file.pdf")}))
        target = tmp_path / "file.pdf"

        run(_with_client(server, lambda c: c.download(server.url("/files/1/download"), str(target))))

        assert target.read_bytes() == b"signed-bytes"
        assert server.requests_for("/files/1/download")[0]["headers"]["Authorization"] == "Bearer token-123"
        assert "Authorization" not in files_host.requests_for("/signed/file.pdf")[0]["headers"]
    finally:
        files_host.stop()
