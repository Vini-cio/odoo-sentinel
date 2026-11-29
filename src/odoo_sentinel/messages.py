"""Telegram message formatting (HTML parse mode)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from html import escape

from .alerting import Kind, Notification
from .checks import CheckResult, Status


def format_duration(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    minutes = s // 60
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h {minutes:02d} min"
    days, hours = divmod(hours, 24)
    return f"{days} d {hours} h"


def format_notifications(hostname: str, notifications: Iterable[Notification]) -> str:
    lines = [f"<b>{escape(hostname)}</b>"]
    for n in notifications:
        name = f"<b>{escape(n.result.name)}</b>"
        detail = escape(n.result.detail)
        icon = n.result.status.icon
        if n.kind is Kind.NEW:
            lines.append(f"{icon} {name}: {detail}")
        elif n.kind is Kind.ESCALATED:
            lines.append(f"{icon} {name} got worse: {detail}")
        elif n.kind is Kind.REMINDER:
            lines.append(f"{icon} {name} still failing ({format_duration(n.duration)}): {detail}")
        else:
            lines.append(f"{Status.OK.icon} {name} recovered after {format_duration(n.duration)}")
    return "\n".join(lines)


def format_report(hostname: str, results: Sequence[CheckResult]) -> str:
    worst = max((r.status for r in results), default=Status.OK)
    problems = sum(r.status is not Status.OK for r in results)
    summary = "all checks OK" if not problems else f"{problems} problem(s)"
    lines = [f"{worst.icon} <b>{escape(hostname)}</b>: {summary}"]
    for r in sorted(results, key=lambda r: (-r.status, r.name)):
        lines.append(f"{r.status.icon} {escape(r.name)}: {escape(r.detail)}")
    return "\n".join(lines)
