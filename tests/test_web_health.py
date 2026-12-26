import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from rprecorder.cli import web


class Handler(BaseHTTPRequestHandler):
    status = 200

    def do_GET(self) -> None:
        self.send_response(self.status if self.path == "/api/channels" else 404)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[HTTPServer]:
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever)
    thread.start()
    yield httpd
    httpd.shutdown()
    thread.join()
    httpd.server_close()


@pytest.mark.parametrize("host", ["127.0.0.1", "0.0.0.0"])
def test_running(server: HTTPServer, host: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    healthy, message = web.check(host, server.server_port)
    assert healthy, message


def test_failing(server: HTTPServer, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(Handler, "status", 500)
    healthy, message = web.check("127.0.0.1", server.server_port)
    assert not healthy
    assert "500" in message


def test_not_running():
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    healthy, message = web.check("127.0.0.1", port)
    assert not healthy
    assert "does not answer" in message
