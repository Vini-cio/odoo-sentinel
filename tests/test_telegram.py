from __future__ import annotations

import json
import urllib.error
from typing import Any

import pytest

from odoo_sentinel.telegram import TelegramClient, TelegramError, split_message

TOKEN = "123456:SECRET-token"


class FakeTransport:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, dict[str, Any], float]] = []

    def __call__(self, url: str, body: bytes, timeout: float) -> bytes:
        self.calls.append((url, json.loads(body), timeout))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, bytes):
            return response
        return json.dumps(response).encode()


OK = {"ok": True, "result": {}}


def client(transport: FakeTransport, sleeps: list[float] | None = None) -> TelegramClient:
    record = sleeps if sleeps is not None else []
    return TelegramClient(TOKEN, transport=transport, sleep=record.append)


def test_send_message_payload() -> None:
    transport = FakeTransport(OK)
    client(transport).send_message(42, "<b>hi</b>")
    url, payload, timeout = transport.calls[0]
    assert url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert payload == {
        "chat_id": 42,
        "text": "<b>hi</b>",
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    assert timeout == 10.0


def test_api_error_is_raised() -> None:
    transport = FakeTransport({"ok": False, "description": "Bad Request: chat not found"})
    with pytest.raises(TelegramError, match="chat not found"):
        client(transport).send_message(42, "hi")


def test_network_error_never_leaks_the_token() -> None:
    error = urllib.error.URLError(f"failed https://api.telegram.org/bot{TOKEN}/sendMessage")
    with pytest.raises(TelegramError) as info:
        client(FakeTransport(error)).send_message(42, "hi")
    assert TOKEN not in str(info.value)
    assert "<token>" in str(info.value)
    assert info.value.__suppress_context__  # raised `from None`: no chained traceback


def test_invalid_json() -> None:
    with pytest.raises(TelegramError, match="invalid response"):
        client(FakeTransport(b"<html>502</html>")).send_message(1, "x")


def test_rate_limit_waits_and_retries_once() -> None:
    limited = {
        "ok": False,
        "error_code": 429,
        "description": "Too Many Requests",
        "parameters": {"retry_after": 3},
    }
    sleeps: list[float] = []
    transport = FakeTransport(limited, OK)
    client(transport, sleeps).send_message(1, "x")
    assert sleeps == [3]
    assert len(transport.calls) == 2


def test_long_rate_limit_is_not_waited() -> None:
    limited = {"ok": False, "description": "Too Many Requests", "parameters": {"retry_after": 600}}
    sleeps: list[float] = []
    with pytest.raises(TelegramError) as info:
        client(FakeTransport(limited), sleeps).send_message(1, "x")
    assert info.value.retry_after == 600
    assert sleeps == []


def test_long_message_is_split() -> None:
    transport = FakeTransport(OK, OK)
    text = "\n".join(["x" * 99] * 50)  # 4999 chars
    client(transport).send_message(1, text)
    assert len(transport.calls) == 2
    assert "\n".join(c[1]["text"] for c in transport.calls) == text


def test_get_updates_uses_long_polling_timeout() -> None:
    transport = FakeTransport({"ok": True, "result": [{"update_id": 7}]})
    assert client(transport).get_updates(offset=5, poll_timeout=30) == [{"update_id": 7}]
    _, payload, timeout = transport.calls[0]
    assert payload["offset"] == 5
    assert payload["timeout"] == 30
    assert timeout == 40


def test_empty_token_rejected() -> None:
    with pytest.raises(ValueError, match="empty"):
        TelegramClient("")


@pytest.mark.parametrize(
    ("text", "limit", "chunks"),
    [
        ("short", 10, ["short"]),
        ("aaaa\nbbbb\ncccc", 9, ["aaaa\nbbbb", "cccc"]),
        ("abcdefghij", 4, ["abcd", "efgh", "ij"]),
        ("ab\nabcdefghij", 4, ["ab", "abcd", "efgh", "ij"]),
        ("", 10, [""]),
    ],
)
def test_split_message(text: str, limit: int, chunks: list[str]) -> None:
    assert split_message(text, limit) == chunks
