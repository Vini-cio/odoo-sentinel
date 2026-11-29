"""Turn check results into notifications without flooding the chat.

Per check, the alerter keeps a tiny state machine persisted as JSON:

    OK --problem--> NEW alert --still bad, cooldown elapsed--> REMINDER
                      |  \\--got worse (WARN -> FAIL)--> ESCALATED
                      \\--back to OK--> RECOVERED (with downtime)

``evaluate()`` only *plans* the notifications; ``commit()`` persists the new
state. The caller commits after the message was delivered, so an alert that
could not be sent (Telegram down, network blip) is retried on the next run
instead of being silently lost.
"""

from __future__ import annotations

import contextlib
import enum
import json
import logging
import os
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .checks import CheckResult, Status

log = logging.getLogger(__name__)

State = dict[str, dict[str, Any]]


class Kind(enum.Enum):
    NEW = "new"
    ESCALATED = "escalated"
    REMINDER = "reminder"
    RECOVERED = "recovered"


@dataclass(frozen=True)
class Notification:
    kind: Kind
    result: CheckResult
    duration: float  # seconds since the problem started


@dataclass(frozen=True)
class Evaluation:
    notifications: list[Notification]
    state: State


@dataclass
class Alerter:
    state_path: Path
    cooldown_seconds: float = 1800.0
    clock: Callable[[], float] = time.time

    def evaluate(self, results: Iterable[CheckResult]) -> Evaluation:
        now = self.clock()
        previous = self._load()
        state: State = {}
        notifications: list[Notification] = []

        for result in results:
            prev = previous.get(result.name)

            if result.status is Status.OK:
                if prev is not None:
                    notifications.append(Notification(Kind.RECOVERED, result, now - prev["since"]))
                continue

            if prev is None:
                state[result.name] = {"status": result.status.name, "since": now, "last_alert": now}
                notifications.append(Notification(Kind.NEW, result, 0.0))
                continue

            entry = dict(prev, status=result.status.name)
            kind: Kind | None = None
            if result.status > Status[prev["status"]]:
                kind = Kind.ESCALATED
            elif now - prev["last_alert"] >= self.cooldown_seconds:
                kind = Kind.REMINDER
            if kind is not None:
                entry["last_alert"] = now
                notifications.append(Notification(kind, result, now - prev["since"]))
            state[result.name] = entry

        # Checks that disappeared from the config are dropped from the state.
        return Evaluation(notifications, state)

    def commit(self, evaluation: Evaluation) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.state_path.parent, prefix=".state-", suffix=".json")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(evaluation.state, fh, indent=2, sort_keys=True)
            os.replace(tmp, self.state_path)  # atomic: never a half-written state file
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def _load(self) -> State:
        try:
            raw = json.loads(self.state_path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            log.warning("ignoring unreadable state file %s: %s", self.state_path, exc)
            return {}
        if not isinstance(raw, dict):
            return {}
        return {name: entry for name, entry in raw.items() if _valid_entry(entry)}


def _valid_entry(entry: Any) -> bool:
    return (
        isinstance(entry, dict)
        and entry.get("status") in Status.__members__
        and isinstance(entry.get("since"), int | float)
        and isinstance(entry.get("last_alert"), int | float)
    )
