"""A small fake Canvas server for tests.

It runs a real HTTP server on 127.0.0.1 in a background thread, so the exporter's
HTTP client is exercised end to end (headers, cookies, redirects, pagination)
without a Canvas account.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit


class Response:
    def __init__(self, status=200, body=b"", headers=None):
        self.status = status
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.headers = headers or {}


def json_response(data, status=200, headers=None):
    return Response(status, json.dumps(data), {"Content-Type": "application/json", **(headers or {})})


class FakeCanvas:
    """Serve canned responses by path. Each request is recorded in `requests`."""

    def __init__(self, host="127.0.0.1"):
        self.host = host
        self.routes = {}
        self.requests = []
        self._server = None
        self._thread = None

    # -- route helpers -----------------------------------------------------

    def add(self, path, *responses):
        """Serve `responses` in order for `path`; the last one repeats."""
        self.routes[path] = list(responses)

    def add_json(self, path, data, status=200, headers=None):
        self.add(path, json_response(data, status, headers))

    def add_list(self, path, items):
        """Serve a paginated list, honoring per_page and adding Link: rel="next" headers."""
        self.routes[path] = ("list", list(items))

    def add_handler(self, path, handler):
        """Serve `handler(query)`, which returns a Response, for `path`."""
        self.routes[path] = ("handler", handler)

    def add_file(self, path, content):
        self.add(path, Response(200, content, {"Content-Type": "application/octet-stream"}))

    # -- server ------------------------------------------------------------

    @property
    def base_url(self):
        return f"http://{self.host}:{self._server.server_address[1]}"

    def url(self, path):
        return self.base_url + path

    def start(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fake._handle(self)

            def log_message(self, *args):
                pass

        self._server = ThreadingHTTPServer((self.host, 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._server.shutdown()
        self._server.server_close()

    def requests_for(self, path):
        return [r for r in self.requests if r["path"] == path]

    def _handle(self, handler):
        parts = urlsplit(handler.path)
        query = parse_qs(parts.query)
        self.requests.append({"path": parts.path, "query": query, "headers": dict(handler.headers)})

        route = self.routes.get(parts.path)
        if route is None:
            response = json_response({"errors": [{"message": "The specified resource does not exist."}]}, 404)
        elif isinstance(route, tuple) and route[0] == "list":
            response = self._page(parts.path, query, route[1])
        elif isinstance(route, tuple) and route[0] == "handler":
            response = route[1](query)
        else:
            response = route.pop(0) if len(route) > 1 else route[0]

        handler.send_response(response.status)
        for name, value in response.headers.items():
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(response.body)))
        handler.end_headers()
        handler.wfile.write(response.body)

    def _page(self, path, query, items):
        per_page = int(query.get("per_page", ["10"])[0])
        page = int(query.get("page", ["1"])[0])
        start = (page - 1) * per_page
        headers = {}
        if start + per_page < len(items):
            next_query = {k: v[0] for k, v in query.items()}
            next_query["page"] = str(page + 1)
            headers["Link"] = f'<{self.url(path)}?{urlencode(next_query)}>; rel="next"'
        return json_response(items[start : start + per_page], headers=headers)
