"""Telegram commands: /status, /ping, /help.

Only chats listed in the config are answered. Anyone can find a bot by its
username and message it; a /status reply leaks hostnames, tenants and disk
usage, so messages from other chats are ignored (and logged).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from html import escape
from typing import Any, Protocol

from .telegram import TelegramError

log = logging.getLogger(__name__)

HELP = (
    "<b>odoo-sentinel</b>\n"
    "/status - run every check now\n"
    "/ping - is the sentinel alive?\n"
    "/help - this message"
)


class BotClient(Protocol):
    def send_message(self, chat_id: int, text: str) -> None: ...

    def get_updates(self, offset: int, poll_timeout: int) -> list[dict[str, Any]]: ...


@dataclass
class CommandBot:
    client: BotClient
    allowed_chat_ids: frozenset[int]
    status_report: Callable[[], str]
    hostname: str
    offset: int = 0

    def skip_pending(self) -> None:
        """Forget commands sent while the sentinel was down (no burst of stale replies)."""
        updates = self.client.get_updates(offset=-1, poll_timeout=0)
        if updates:
            self.offset = int(updates[-1]["update_id"]) + 1

    def poll(self, timeout: int) -> None:
        for update in self.client.get_updates(self.offset, timeout):
            update_id = update.get("update_id")
            if isinstance(update_id, int):
                self.offset = max(self.offset, update_id + 1)
            try:
                self.handle(update)
            except TelegramError as exc:
                log.warning("could not answer update %s: %s", update_id, exc)

    def handle(self, update: Mapping[str, Any]) -> None:
        message = update.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        text = message.get("text") or ""
        if not isinstance(chat_id, int) or not text.startswith("/"):
            return
        if chat_id not in self.allowed_chat_ids:
            log.warning("ignoring command from unauthorized chat %s", chat_id)
            return
        # "/status@MySentinelBot args" -> "/status"
        command = text.split()[0].split("@")[0].lower()
        self.client.send_message(chat_id, self.reply_for(command))

    def reply_for(self, command: str) -> str:
        if command in ("/start", "/help"):
            return HELP
        if command == "/status":
            return self.status_report()
        if command == "/ping":
            return f"pong from <b>{escape(self.hostname)}</b>"
        return "Unknown command. Try /help"
