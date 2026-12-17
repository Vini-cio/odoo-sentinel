"""Health checks.

Every check is a small object with a ``name`` and a ``run()`` method that
returns a :class:`CheckResult`. Checks never raise on an unhealthy target:
"the thing is down" is a normal result, not an exception. Anything that
talks to the outside world (clock, filesystem, database driver) can be
injected, so each check is unit-tested without a real server.
"""

from __future__ import annotations

import enum
import shutil
import socket
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


class Status(enum.IntEnum):
    """Ordered so that ``max()`` gives the worst status."""

    OK = 0
    WARN = 1
    FAIL = 2

    @property
    def icon(self) -> str:
        return {Status.OK: "✅", Status.WARN: "⚠️", Status.FAIL: "🔴"}[self]


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    detail: str


class Check(Protocol):
    name: str

    def run(self) -> CheckResult: ...


def run_checks(checks: Iterable[Check]) -> list[CheckResult]:
    """Run every check; a check that crashes is reported, never propagated."""
    results = []
    for check in checks:
        try:
            results.append(check.run())
        except Exception as exc:  # noqa: BLE001 - one broken check must not hide the others
            results.append(CheckResult(check.name, Status.FAIL, f"check crashed: {exc!r}"))
    return results


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _grade(value: float, warn: float, fail: float) -> Status:
    if value >= fail:
        return Status.FAIL
    if value >= warn:
        return Status.WARN
    return Status.OK


@dataclass
class HttpCheck:
    """GET a URL (typically ``https://<tenant>.example.com/web/health``)."""

    name: str
    url: str
    timeout: float = 10.0
    slow_ms: int = 3000
    clock: Callable[[], float] = time.monotonic

    def run(self) -> CheckResult:
        # http(s) only: enforced when the config is loaded.
        request = urllib.request.Request(self.url, headers={"User-Agent": "odoo-sentinel"})  # noqa: S310
        start = self.clock()
        try:
            # URL comes from the operator's config file, not from user input.
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                code = response.status
        except urllib.error.HTTPError as exc:
            return CheckResult(self.name, Status.FAIL, f"HTTP {exc.code}")
        except OSError as exc:  # URLError, timeouts, connection refused...
            reason = getattr(exc, "reason", exc)
            return CheckResult(self.name, Status.FAIL, f"unreachable: {reason}")
        elapsed_ms = int((self.clock() - start) * 1000)
        if elapsed_ms >= self.slow_ms:
            return CheckResult(self.name, Status.WARN, f"HTTP {code}, slow: {elapsed_ms} ms")
        return CheckResult(self.name, Status.OK, f"HTTP {code} in {elapsed_ms} ms")


@dataclass
class TcpCheck:
    """Something must accept TCP connections (e.g. Odoo's gevent port 8072)."""

    name: str
    host: str
    port: int
    timeout: float = 5.0

    def run(self) -> CheckResult:
        target = f"{self.host}:{self.port}"
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout):
                pass
        except OSError as exc:
            return CheckResult(self.name, Status.FAIL, f"{target} not reachable ({exc})")
        return CheckResult(self.name, Status.OK, f"{target} listening")


@dataclass
class DiskCheck:
    path: str = "/"
    warn_percent: float = 80
    fail_percent: float = 90
    name: str = ""
    usage: Callable[[str], Any] = shutil.disk_usage

    def __post_init__(self) -> None:
        if not self.name:
            self.name = f"disk {self.path}"

    def run(self) -> CheckResult:
        usage = self.usage(self.path)
        percent = usage.used * 100 / usage.total
        free_gb = usage.free / 1024**3
        return CheckResult(
            self.name,
            _grade(percent, self.warn_percent, self.fail_percent),
            f"{percent:.0f}% used, {free_gb:.1f} GB free",
        )


def parse_meminfo(text: str) -> dict[str, int]:
    """Parse /proc/meminfo into ``{"MemTotal": kB, ...}``."""
    values = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            values[key.strip()] = int(parts[0])
    return values


@dataclass
class MemoryCheck:
    """RAM in use, based on MemAvailable (what the kernel can still hand out)."""

    warn_percent: float = 85
    fail_percent: float = 95
    name: str = "memory"
    meminfo: Path = Path("/proc/meminfo")

    def run(self) -> CheckResult:
        try:
            info = parse_meminfo(self.meminfo.read_text())
            total = info["MemTotal"]
        except (OSError, KeyError):
            return CheckResult(self.name, Status.WARN, f"cannot read {self.meminfo} (Linux only)")
        available = info.get("MemAvailable", info.get("MemFree", 0))
        percent = (total - available) * 100 / total
        detail = f"{percent:.0f}% used, {available // 1024} MB available"
        swap_total = info.get("SwapTotal", 0)
        if swap_total:
            swap_used = (swap_total - info.get("SwapFree", 0)) // 1024
            detail += f", swap {swap_used} MB used"
        return CheckResult(self.name, _grade(percent, self.warn_percent, self.fail_percent), detail)


@dataclass
class BackupCheck:
    """The newest backup file must be recent and non-empty.

    With ``per_subdirectory`` every child folder (one per tenant, as written by
    ``backup.sh`` in odoo-multitenant-stack) is checked on its own, so one
    tenant whose backup keeps failing is not hidden by the others.

    ``pattern`` may list several kinds of file that make up one backup (for
    Odoo: the database dump *and* the filestore archive). Each one must be
    fresh: a recent dump next to a filestore archive from last month is a
    backup that restores without attachments.
    """

    directory: Path
    max_age_hours: float = 26
    pattern: str | tuple[str, ...] = "*.dump"
    per_subdirectory: bool = False
    name: str = "backups"
    clock: Callable[[], float] = time.time

    @property
    def patterns(self) -> tuple[str, ...]:
        return (self.pattern,) if isinstance(self.pattern, str) else self.pattern

    def _newest(self, folder: Path, pattern: str) -> Path | None:
        files = (p for p in folder.rglob(pattern) if p.is_file())
        return max(files, key=lambda p: p.stat().st_mtime, default=None)

    def run(self) -> CheckResult:
        if not self.directory.is_dir():
            return CheckResult(self.name, Status.FAIL, f"{self.directory} not found")
        if self.per_subdirectory:
            groups = sorted(d for d in self.directory.iterdir() if d.is_dir())
            if not groups:
                return CheckResult(self.name, Status.FAIL, f"no folders in {self.directory}")
        else:
            groups = [self.directory]

        now = self.clock()
        problems: list[str] = []
        ages: list[float] = []
        several = len(self.patterns) > 1
        for folder in groups:
            for pattern in self.patterns:
                label = folder.name if self.per_subdirectory else str(folder)
                what = f"last {pattern}" if several else "last backup"
                newest = self._newest(folder, pattern)
                if newest is None:
                    problems.append(f"{label}: no {pattern} files")
                    continue
                stat = newest.stat()
                if stat.st_size == 0:
                    problems.append(f"{label}: newest backup {newest.name} is empty")
                    continue
                age = (now - stat.st_mtime) / 3600
                if age > self.max_age_hours:
                    problems.append(f"{label}: {what} {age:.0f} h ago")
                else:
                    ages.append(age)

        if problems:
            return CheckResult(self.name, Status.FAIL, "; ".join(problems))
        return CheckResult(
            self.name, Status.OK, f"{len(groups)} set(s) fresh, oldest {max(ages):.1f} h"
        )


CONNECTIONS_SQL = "SELECT count(*), current_setting('max_connections')::int FROM pg_stat_activity"

# Long-running queries and sessions stuck on locks are what a bot hammering
# the public website (website_visitor inserts) or a runaway report look like.
# pg_dump and pg_restore are long by nature: the nightly backup of a big
# database would otherwise raise a warning every night. They still count for
# lock waits, where they matter.
ACTIVITY_SQL = """
SELECT
    count(*) FILTER (WHERE long_running),
    coalesce(max(running_for) FILTER (WHERE countable), 0)::int,
    count(*) FILTER (WHERE wait_event_type = 'Lock')
FROM (
    SELECT
        wait_event_type,
        extract(epoch FROM now() - query_start) AS running_for,
        state = 'active' AND application_name NOT IN ('pg_dump', 'pg_restore') AS countable,
        state = 'active' AND application_name NOT IN ('pg_dump', 'pg_restore')
            AND now() - query_start > %s * interval '1 second' AS long_running
    FROM pg_stat_activity
    WHERE pid <> pg_backend_pid() AND backend_type = 'client backend'
) AS sessions
"""


def _psycopg_connect(dsn: str) -> Any:
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError("needs psycopg: pip install 'odoo-sentinel[postgres]'") from exc
    return psycopg.connect(dsn, connect_timeout=5)


@dataclass
class PostgresCheck:
    """Connection usage, long-running queries and lock waits.

    The role only needs ``pg_monitor`` to see every session.
    """

    dsn: str
    name: str = "postgres"
    max_connections_percent: float = 80
    long_query_seconds: int = 300
    connect: Callable[[str], Any] | None = None

    def run(self) -> CheckResult:
        connect = self.connect or _psycopg_connect
        try:
            conn = connect(self.dsn)
        except Exception as exc:  # noqa: BLE001 - driver errors have no common base without psycopg
            return CheckResult(self.name, Status.FAIL, f"cannot connect: {exc}")
        try:
            with conn.cursor() as cur:
                cur.execute(CONNECTIONS_SQL)
                used, max_conn = cur.fetchone()
                cur.execute(ACTIVITY_SQL, (self.long_query_seconds,))
                long_queries, longest, lock_waits = cur.fetchone()
        finally:
            conn.close()

        percent = used * 100 / max_conn
        detail = [f"{used}/{max_conn} connections"]
        status = Status.OK
        if percent >= self.max_connections_percent:
            status = Status.WARN
            detail[0] += f" ({percent:.0f}%)"
        if long_queries:
            status = Status.WARN
            detail.append(
                f"{_plural(long_queries, 'query', 'queries')} running"
                f" > {self.long_query_seconds} s (longest {longest} s)"
            )
        if lock_waits:
            status = Status.WARN
            detail.append(f"{_plural(lock_waits, 'session', 'sessions')} waiting on locks")
        return CheckResult(self.name, status, ", ".join(detail))
