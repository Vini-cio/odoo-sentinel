from __future__ import annotations

import http.server
import socket
import threading
from collections.abc import Iterator
from typing import Any

import pytest


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        code = {"/ok": 200, "/error": 500}.get(self.path, 404)
        self.send_response(code)
        self.end_headers()
        self.wfile.write(b"x")

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def http_server() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


@pytest.fixture
def listening_port() -> Iterator[int]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        yield s.getsockname()[1]


@pytest.fixture
def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class FakeClient:
    """Stands in for TelegramClient in bot and CLI tests."""

    def __init__(self, updates: list[dict[str, Any]] | None = None, fail: bool = False) -> None:
        self.sent: list[tuple[int, str]] = []
        self.updates = list(updates or [])
        self.offsets: list[int] = []
        self.fail = fail
        self.broken_chats: set[int] = set()

    def send_message(self, chat_id: int, text: str) -> None:
        from odoo_sentinel.telegram import TelegramError

        if self.fail:
            raise TelegramError("sendMessage: network error")
        if chat_id in self.broken_chats:
            raise TelegramError("sendMessage: Bad Request: chat not found")
        self.sent.append((chat_id, text))

    def get_updates(self, offset: int, poll_timeout: int) -> list[dict[str, Any]]:
        self.offsets.append(offset)
        updates, self.updates = self.updates, []
        return updates


def message(update_id: int, chat_id: int, text: str) -> dict[str, Any]:
    return {"update_id": update_id, "message": {"chat": {"id": chat_id}, "text": text}}
