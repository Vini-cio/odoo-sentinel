from __future__ import annotations

import logging

import pytest
from conftest import FakeClient, message

from odoo_sentinel.bot import HELP, CommandBot

ADMIN = 111
STRANGER = 999


def make_bot(client: FakeClient) -> CommandBot:
    return CommandBot(client, frozenset({ADMIN}), lambda: "REPORT", "vps-1")


@pytest.mark.parametrize(
    ("text", "reply"),
    [
        ("/status", "REPORT"),
        ("/status@MySentinelBot", "REPORT"),
        ("/STATUS now", "REPORT"),
        ("/ping", "pong from <b>vps-1</b>"),
        ("/help", HELP),
        ("/start", HELP),
        ("/reboot", "Unknown command. Try /help"),
    ],
)
def test_commands(text: str, reply: str) -> None:
    client = FakeClient([message(1, ADMIN, text)])
    make_bot(client).poll(timeout=1)
    assert client.sent == [(ADMIN, reply)]


def test_unauthorized_chat_is_ignored(caplog: pytest.LogCaptureFixture) -> None:
    client = FakeClient([message(1, STRANGER, "/status")])
    with caplog.at_level(logging.WARNING):
        make_bot(client).poll(timeout=1)
    assert client.sent == []
    assert "unauthorized chat 999" in caplog.text


@pytest.mark.parametrize(
    "update",
    [
        message(1, ADMIN, "hello"),
        {"update_id": 1, "edited_message": {}},
        {"update_id": 1, "message": {"chat": {}, "text": "/status"}},
    ],
)
def test_non_commands_are_ignored(update: dict[str, object]) -> None:
    client = FakeClient([update])
    make_bot(client).poll(timeout=1)
    assert client.sent == []


def test_offset_advances() -> None:
    client = FakeClient([message(5, ADMIN, "/ping"), message(6, ADMIN, "/ping")])
    bot = make_bot(client)
    bot.poll(timeout=1)
    bot.poll(timeout=1)
    assert client.offsets == [0, 7]


def test_skip_pending_drops_old_commands() -> None:
    client = FakeClient([message(41, ADMIN, "/status")])
    bot = make_bot(client)
    bot.skip_pending()
    assert client.offsets == [-1]
    assert bot.offset == 42
    assert client.sent == []


def test_skip_pending_with_no_updates() -> None:
    bot = make_bot(FakeClient())
    bot.skip_pending()
    assert bot.offset == 0


def test_send_failure_does_not_stop_polling() -> None:
    client = FakeClient([message(1, ADMIN, "/ping")], fail=True)
    bot = make_bot(client)
    bot.poll(timeout=1)  # must not raise
    assert bot.offset == 2
