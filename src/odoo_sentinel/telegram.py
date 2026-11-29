"""Minimal Telegram Bot API client (stdlib only).

Only what the sentinel needs: sendMessage and getUpdates. The HTTP layer is
a plain function, so tests replace it with a fake and never hit the network.

The bot token is part of every request URL. Error messages are redacted and
exceptions are re-raised ``from None`` so the token never ends up in logs or
tracebacks.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

API_URL = "https://api.telegram.org"
MAX_MESSAGE_LENGTH = 4096
MAX_RETRY_AFTER = 30  # seconds we are willing to wait on a 429

Transport = Callable[[str, bytes, float], bytes]


class TelegramError(Exception):
    def __init__(self, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def urllib_transport(url: str, body: bytes, timeout: float) -> bytes:
    request = urllib.request.Request(  # noqa: S310 - fixed https API URL
        url, data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        # Fixed https://api.telegram.org URL.
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            data: bytes = response.read()
            return data
    except urllib.error.HTTPError as exc:
        # Telegram explains errors in a JSON body (chat not found, retry_after...).
        error_body: bytes = exc.read()
        return error_body


def split_message(text: str, limit: int = MAX_MESSAGE_LENGTH) -> list[str]:
    """Split on line boundaries so each chunk fits in one Telegram message."""
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or [""]


class TelegramClient:
    def __init__(
        self,
        token: str,
        *,
        timeout: float = 10.0,
        transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
        api_url: str = API_URL,
    ) -> None:
        if not token:
            raise ValueError("Telegram token is empty")
        self._token = token
        self._timeout = timeout
        self._transport = transport
        self._sleep = sleep
        self._api_url = api_url.rstrip("/")

    def _redact(self, text: str) -> str:
        return text.replace(self._token, "<token>")

    def call(self, method: str, params: dict[str, Any], *, timeout: float | None = None) -> Any:
        """Call a Bot API method; on HTTP 429 wait ``retry_after`` and retry once."""
        try:
            return self._call_once(method, params, timeout)
        except TelegramError as exc:
            if exc.retry_after is None or exc.retry_after > MAX_RETRY_AFTER:
                raise
            self._sleep(exc.retry_after)
        return self._call_once(method, params, timeout)

    def _call_once(self, method: str, params: dict[str, Any], timeout: float | None) -> Any:
        url = f"{self._api_url}/bot{self._token}/{method}"
        body = json.dumps(params).encode()
        try:
            raw = self._transport(url, body, self._timeout if timeout is None else timeout)
        except OSError as exc:
            raise TelegramError(self._redact(f"{method}: network error: {exc}")) from None
        try:
            data = json.loads(raw)
        except ValueError:
            raise TelegramError(f"{method}: invalid response from Telegram") from None
        if not isinstance(data, dict) or not data.get("ok"):
            data = data if isinstance(data, dict) else {}
            retry_after = (data.get("parameters") or {}).get("retry_after")
            description = data.get("description", "unknown error")
            raise TelegramError(self._redact(f"{method}: {description}"), retry_after=retry_after)
        return data.get("result")

    def send_message(self, chat_id: int, text: str) -> None:
        for chunk in split_message(text):
            self.call(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": chunk,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
            )

    def get_updates(self, offset: int, poll_timeout: int) -> list[dict[str, Any]]:
        """Long polling: Telegram holds the request up to ``poll_timeout`` seconds."""
        result = self.call(
            "getUpdates",
            {"offset": offset, "timeout": poll_timeout, "allowed_updates": ["message"]},
            timeout=poll_timeout + 10,
        )
        return result if isinstance(result, list) else []
