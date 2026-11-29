from __future__ import annotations

import json
from pathlib import Path

import pytest

from odoo_sentinel.alerting import Alerter, Kind
from odoo_sentinel.checks import CheckResult, Status
from odoo_sentinel.messages import format_duration, format_notifications, format_report


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def bad(name: str = "web", status: Status = Status.FAIL, detail: str = "down") -> CheckResult:
    return CheckResult(name, status, detail)


def good(name: str = "web") -> CheckResult:
    return CheckResult(name, Status.OK, "fine")


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def alerter(tmp_path: Path, clock: Clock) -> Alerter:
    return Alerter(tmp_path / "state" / "state.json", cooldown_seconds=600, clock=clock)


def run(alerter: Alerter, *results: CheckResult) -> list[Kind]:
    evaluation = alerter.evaluate(results)
    alerter.commit(evaluation)
    return [n.kind for n in evaluation.notifications]


def test_first_failure_alerts_once(alerter: Alerter, clock: Clock) -> None:
    assert run(alerter, bad()) == [Kind.NEW]
    clock.now += 60
    assert run(alerter, bad()) == []


def test_reminder_after_cooldown(alerter: Alerter, clock: Clock) -> None:
    run(alerter, bad())
    clock.now += 600
    evaluation = alerter.evaluate([bad()])
    assert [n.kind for n in evaluation.notifications] == [Kind.REMINDER]
    assert evaluation.notifications[0].duration == 600
    alerter.commit(evaluation)
    clock.now += 300
    assert run(alerter, bad()) == []  # cooldown restarts from the reminder


def test_escalation_is_immediate(alerter: Alerter, clock: Clock) -> None:
    run(alerter, bad(status=Status.WARN))
    clock.now += 10
    assert run(alerter, bad(status=Status.FAIL)) == [Kind.ESCALATED]


def test_improvement_is_silent(alerter: Alerter, clock: Clock) -> None:
    run(alerter, bad(status=Status.FAIL))
    clock.now += 10
    assert run(alerter, bad(status=Status.WARN)) == []
    clock.now += 10
    assert run(alerter, bad(status=Status.FAIL)) == [Kind.ESCALATED]


def test_recovery_reports_downtime(alerter: Alerter, clock: Clock) -> None:
    run(alerter, bad())
    clock.now += 3720
    evaluation = alerter.evaluate([good()])
    assert [(n.kind, n.duration) for n in evaluation.notifications] == [(Kind.RECOVERED, 3720)]
    alerter.commit(evaluation)
    assert run(alerter, good()) == []


def test_undelivered_alert_is_retried(alerter: Alerter) -> None:
    alerter.evaluate([bad()])  # not committed: delivery failed
    assert run(alerter, bad()) == [Kind.NEW]


def test_state_survives_restart(tmp_path: Path, clock: Clock) -> None:
    path = tmp_path / "state.json"
    run(Alerter(path, 600, clock), bad())
    assert run(Alerter(path, 600, clock), bad()) == []


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", json.dumps({"web": {"status": "BOGUS", "since": 1, "last_alert": 1}})],
)
def test_unusable_state_starts_fresh(alerter: Alerter, content: str) -> None:
    alerter.state_path.parent.mkdir(parents=True)
    alerter.state_path.write_text(content)
    assert run(alerter, bad()) == [Kind.NEW]


def test_removed_checks_are_pruned(alerter: Alerter) -> None:
    run(alerter, bad("a"), bad("b"))
    run(alerter, bad("a"))
    assert set(json.loads(alerter.state_path.read_text())) == {"a"}


def test_commit_leaves_no_temp_files(alerter: Alerter) -> None:
    run(alerter, bad())
    assert [p.name for p in alerter.state_path.parent.iterdir()] == ["state.json"]


# --- messages ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(5, "5 s"), (125, "2 min"), (3720, "1 h 02 min"), (93_600, "1 d 2 h")],
)
def test_format_duration(seconds: float, text: str) -> None:
    assert format_duration(seconds) == text


def test_notifications_are_html_escaped(alerter: Alerter, clock: Clock) -> None:
    evaluation = alerter.evaluate([bad("<acme>", detail="a & b")])
    text = format_notifications("vps<1>", evaluation.notifications)
    assert "<b>vps&lt;1&gt;</b>" in text
    assert "&lt;acme&gt;" in text
    assert "a &amp; b" in text


def test_notification_wording(alerter: Alerter, clock: Clock) -> None:
    run(alerter, bad("w", Status.WARN), bad("r"), bad("f"))
    clock.now += 900
    evaluation = alerter.evaluate([bad("w", Status.FAIL), bad("r"), good("f")])
    text = format_notifications("vps", evaluation.notifications)
    assert "w</b> got worse" in text
    assert "r</b> still failing (15 min)" in text
    assert "f</b> recovered after 15 min" in text


def test_report_lists_problems_first() -> None:
    report = format_report("vps", [good("a"), bad("z", Status.WARN), bad("m")])
    lines = report.splitlines()
    assert lines[0] == "🔴 <b>vps</b>: 2 problem(s)"
    assert [line.split()[1] for line in lines[1:]] == ["m:", "z:", "a:"]
    assert format_report("vps", [good()]).startswith("✅ <b>vps</b>: all checks OK")
