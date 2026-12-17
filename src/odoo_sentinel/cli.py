"""Command line: ``odoo-sentinel check | run | test-telegram``."""

from __future__ import annotations

import argparse
import logging
import math
import sys
import time
from collections.abc import Callable, Sequence
from html import escape
from pathlib import Path

from . import __version__
from .alerting import Alerter
from .bot import CommandBot
from .checks import CheckResult, Status, run_checks
from .config import Config, ConfigError, load_config
from .messages import format_notifications, format_report
from .telegram import TelegramClient, TelegramError

log = logging.getLogger("odoo_sentinel")

DEFAULT_CONFIG = Path("/etc/odoo-sentinel/sentinel.toml")
MAX_POLL_SECONDS = 50


def make_client(cfg: Config) -> TelegramClient | None:
    return TelegramClient(cfg.telegram.token) if cfg.telegram else None


def broadcast(client: TelegramClient, chat_ids: Sequence[int], text: str) -> int:
    """Send ``text`` to every chat; return how many chats accepted it."""
    delivered = 0
    for chat_id in chat_ids:
        try:
            client.send_message(chat_id, text)
        except TelegramError as exc:
            log.error("could not notify chat %s: %s", chat_id, exc)
        else:
            delivered += 1
    return delivered


def run_cycle(cfg: Config, alerter: Alerter, client: TelegramClient | None) -> list[CheckResult]:
    """Run the checks, send what changed, and persist state only once delivered.

    "Delivered" means at least one chat got the message. Waiting for every
    chat would resend the alert on every run to the chats that did get it
    whenever one chat is permanently broken (bot removed from a group,
    blocked by a user): exactly the flood the alerter exists to prevent.
    """
    results = run_checks(cfg.checks)
    evaluation = alerter.evaluate(results)
    if evaluation.notifications:
        text = format_notifications(cfg.hostname, evaluation.notifications)
        if client is not None and cfg.telegram is not None:
            if not broadcast(client, cfg.telegram.chat_ids, text):
                log.warning("alert not delivered to any chat, it will be retried on the next run")
                return results
        else:
            log.warning("alert (Telegram not configured):\n%s", text)
    alerter.commit(evaluation)
    return results


def serve(
    cfg: Config,
    alerter: Alerter,
    client: TelegramClient | None,
    *,
    should_continue: Callable[[], bool] = lambda: True,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Check every ``interval_seconds``; in between, answer Telegram commands."""
    bot = None
    if client is not None and cfg.telegram is not None:
        bot = CommandBot(
            client=client,
            allowed_chat_ids=frozenset(cfg.telegram.chat_ids),
            status_report=lambda: format_report(cfg.hostname, run_checks(cfg.checks)),
            hostname=cfg.hostname,
        )
        try:
            bot.skip_pending()
        except TelegramError as exc:
            log.warning("could not reach Telegram: %s", exc)

    next_check = clock()
    while should_continue():
        if clock() >= next_check:
            for r in run_cycle(cfg, alerter, client):
                if r.status is not Status.OK:
                    log.warning("%s %s: %s", r.status.name, r.name, r.detail)
            next_check = clock() + cfg.interval_seconds
        wait = max(1, math.ceil(next_check - clock()))
        if bot is None:
            sleep(wait)
            continue
        try:
            bot.poll(min(wait, MAX_POLL_SECONDS))
        except TelegramError as exc:
            log.warning("Telegram polling failed: %s", exc)
            sleep(min(wait, 10))


def _cmd_check(cfg: Config, args: argparse.Namespace) -> int:
    if args.no_alerts:
        results = run_checks(cfg.checks)
    else:
        alerter = Alerter(cfg.state_file, cfg.cooldown_seconds)
        results = run_cycle(cfg, alerter, make_client(cfg))
    for r in results:
        print(f"{r.status.name:<4} {r.name}: {r.detail}")
    return 1 if any(r.status is Status.FAIL for r in results) else 0


def _cmd_run(cfg: Config, args: argparse.Namespace) -> int:
    client = make_client(cfg)
    if client is None:
        log.warning("no [telegram] section: alerts will only be logged")
    log.info(
        "odoo-sentinel %s watching %d checks on %s", __version__, len(cfg.checks), cfg.hostname
    )
    try:
        serve(cfg, Alerter(cfg.state_file, cfg.cooldown_seconds), client)
    except KeyboardInterrupt:
        log.info("stopped")
    return 0


def _cmd_test(cfg: Config, args: argparse.Namespace) -> int:
    client = make_client(cfg)
    if client is None or cfg.telegram is None:
        print("no [telegram] section in the config", file=sys.stderr)
        return 2
    text = f"👋 Test message from odoo-sentinel on <b>{escape(cfg.hostname)}</b>"
    delivered = broadcast(client, cfg.telegram.chat_ids, text)
    print(f"sent to {delivered} of {len(cfg.telegram.chat_ids)} chat(s)")
    return 0 if delivered == len(cfg.telegram.chat_ids) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="odoo-sentinel", description="Health checks and Telegram alerts for Odoo servers."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    def add(
        name: str, help_text: str, func: Callable[[Config, argparse.Namespace], int]
    ) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.add_argument(
            "-c", "--config", type=Path, default=DEFAULT_CONFIG, help=f"default: {DEFAULT_CONFIG}"
        )
        p.set_defaults(func=func)
        return p

    check = add("check", "run every check once (for cron); exit 1 if any check fails", _cmd_check)
    check.add_argument(
        "--no-alerts", action="store_true", help="only print results; no Telegram, no state file"
    )
    add("run", "run forever: periodic checks plus Telegram commands (/status, /ping)", _cmd_run)
    add("test-telegram", "send a test message to every configured chat", _cmd_test)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    func: Callable[[Config, argparse.Namespace], int] = args.func
    return func(cfg, args)
