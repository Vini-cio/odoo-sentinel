from __future__ import annotations

import os
import sys
import time
from collections import namedtuple
from pathlib import Path
from typing import Any

import pytest

from odoo_sentinel.checks import (
    BackupCheck,
    CheckResult,
    DiskCheck,
    HttpCheck,
    MemoryCheck,
    PostgresCheck,
    Status,
    TcpCheck,
    parse_meminfo,
    run_checks,
)

# --- HTTP ----------------------------------------------------------------------


def test_http_ok(http_server: str) -> None:
    result = HttpCheck("acme", f"{http_server}/ok").run()
    assert result.status is Status.OK
    assert "HTTP 200" in result.detail


def test_http_error_status_fails(http_server: str) -> None:
    result = HttpCheck("acme", f"{http_server}/error").run()
    assert result == CheckResult("acme", Status.FAIL, "HTTP 500")


def test_http_unreachable_fails(closed_port: int) -> None:
    result = HttpCheck("acme", f"http://127.0.0.1:{closed_port}/", timeout=2).run()
    assert result.status is Status.FAIL
    assert result.detail.startswith("unreachable")


def test_http_slow_warns(http_server: str) -> None:
    ticks = iter([10.0, 14.5])
    result = HttpCheck("acme", f"{http_server}/ok", slow_ms=3000, clock=lambda: next(ticks)).run()
    assert result.status is Status.WARN
    assert "4500 ms" in result.detail


# --- TCP -----------------------------------------------------------------------


def test_tcp_listening(listening_port: int) -> None:
    assert TcpCheck("gevent", "127.0.0.1", listening_port).run().status is Status.OK


def test_tcp_closed(closed_port: int) -> None:
    result = TcpCheck("gevent", "127.0.0.1", closed_port, timeout=2).run()
    assert result.status is Status.FAIL
    assert f"127.0.0.1:{closed_port}" in result.detail


# --- disk / memory -------------------------------------------------------------

Usage = namedtuple("Usage", "total used free")


@pytest.mark.parametrize(
    ("used", "expected"), [(50, Status.OK), (85, Status.WARN), (95, Status.FAIL)]
)
def test_disk_thresholds(used: int, expected: Status) -> None:
    gb = 1024**3
    check = DiskCheck("/", 80, 90, usage=lambda _: Usage(100 * gb, used * gb, (100 - used) * gb))
    result = check.run()
    assert result.status is expected
    assert result.name == "disk /"
    assert f"{used}% used" in result.detail


MEMINFO = """\
MemTotal:        4000000 kB
MemFree:          200000 kB
MemAvailable:     400000 kB
SwapTotal:       1048576 kB
SwapFree:         524288 kB
HugePages_Total:       0
garbage line
"""


def test_parse_meminfo() -> None:
    info = parse_meminfo(MEMINFO)
    assert info["MemTotal"] == 4_000_000
    assert info["HugePages_Total"] == 0
    assert "garbage line" not in info


def test_memory_uses_memavailable(tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(MEMINFO)
    result = MemoryCheck(85, 95, meminfo=meminfo).run()
    assert result.status is Status.WARN  # 90% used
    assert "90% used" in result.detail
    assert "swap 512 MB used" in result.detail


def test_memory_without_proc(tmp_path: Path) -> None:
    result = MemoryCheck(meminfo=tmp_path / "missing").run()
    assert result.status is Status.WARN
    assert "Linux only" in result.detail


# --- backups -------------------------------------------------------------------


def make_backup(path: Path, age_hours: float, size: int = 10) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    mtime = time.time() - age_hours * 3600
    os.utime(path, (mtime, mtime))


def test_backup_fresh(tmp_path: Path) -> None:
    make_backup(tmp_path / "old.dump", 50)
    make_backup(tmp_path / "new.dump", 2)
    result = BackupCheck(tmp_path, max_age_hours=26).run()
    assert result.status is Status.OK


def test_backup_stale(tmp_path: Path) -> None:
    make_backup(tmp_path / "a.dump", 30)
    result = BackupCheck(tmp_path, max_age_hours=26).run()
    assert result.status is Status.FAIL
    assert "30 h ago" in result.detail


def test_backup_empty_file(tmp_path: Path) -> None:
    make_backup(tmp_path / "a.dump", 1, size=0)
    result = BackupCheck(tmp_path).run()
    assert result.status is Status.FAIL
    assert "empty" in result.detail


def test_backup_no_files(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("x")
    assert BackupCheck(tmp_path).run().status is Status.FAIL


def test_backup_missing_directory(tmp_path: Path) -> None:
    result = BackupCheck(tmp_path / "nope").run()
    assert result.status is Status.FAIL
    assert "not found" in result.detail


def test_backup_per_tenant_reports_only_the_stale_one(tmp_path: Path) -> None:
    make_backup(tmp_path / "acme" / "acme_1.dump", 3)
    make_backup(tmp_path / "bakery" / "bakery_1.dump", 72)
    result = BackupCheck(tmp_path, per_subdirectory=True).run()
    assert result.status is Status.FAIL
    assert "bakery" in result.detail
    assert "acme" not in result.detail


def test_backup_per_tenant_all_fresh(tmp_path: Path) -> None:
    make_backup(tmp_path / "acme" / "acme_1.dump", 3)
    make_backup(tmp_path / "bakery" / "bakery_1.dump", 5)
    result = BackupCheck(tmp_path, per_subdirectory=True).run()
    assert result.status is Status.OK
    assert "2 set(s)" in result.detail


def test_backup_several_patterns_all_fresh(tmp_path: Path) -> None:
    make_backup(tmp_path / "acme" / "acme_1.dump", 3)
    make_backup(tmp_path / "acme" / "acme_1.filestore.tar.gz", 3)
    patterns = ("*.dump", "*.filestore.tar.gz")
    result = BackupCheck(tmp_path, pattern=patterns, per_subdirectory=True).run()
    assert result.status is Status.OK, result.detail


def test_backup_stale_filestore_is_not_hidden_by_a_fresh_dump(tmp_path: Path) -> None:
    make_backup(tmp_path / "acme" / "acme_2.dump", 3)
    make_backup(tmp_path / "acme" / "acme_1.filestore.tar.gz", 50)
    make_backup(tmp_path / "bakery" / "bakery_2.dump", 3)
    patterns = ("*.dump", "*.filestore.tar.gz")
    result = BackupCheck(tmp_path, pattern=patterns, per_subdirectory=True).run()
    assert result.status is Status.FAIL
    assert result.detail == (
        "acme: last *.filestore.tar.gz 50 h ago; bakery: no *.filestore.tar.gz files"
    )


def test_backup_per_tenant_without_folders(tmp_path: Path) -> None:
    assert BackupCheck(tmp_path, per_subdirectory=True).run().status is Status.FAIL


# --- postgres ------------------------------------------------------------------


class FakeCursor:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.rows = rows
        self.executed: list[tuple[str, Any]] = []

    def __enter__(self) -> FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def execute(self, sql: str, params: Any = None) -> None:
        self.executed.append((sql, params))

    def fetchone(self) -> tuple[Any, ...]:
        return self.rows.pop(0)


class FakeConn:
    def __init__(self, rows: list[tuple[Any, ...]]) -> None:
        self.cur = FakeCursor(rows)
        self.closed = False

    def cursor(self) -> FakeCursor:
        return self.cur

    def close(self) -> None:
        self.closed = True


def pg(rows: list[tuple[Any, ...]], **kwargs: Any) -> tuple[CheckResult, FakeConn]:
    conn = FakeConn(rows)
    result = PostgresCheck(dsn="x", connect=lambda _: conn, **kwargs).run()
    return result, conn


def test_postgres_healthy() -> None:
    result, conn = pg([(12, 100), (0, 3, 0)])
    assert result == CheckResult("postgres", Status.OK, "12/100 connections")
    assert conn.closed
    assert conn.cur.executed[1][1] == (300,)


def test_postgres_connections_near_limit() -> None:
    result, _ = pg([(90, 100), (0, 0, 0)])
    assert result.status is Status.WARN
    assert "(90%)" in result.detail


def test_postgres_long_queries_and_locks() -> None:
    result, _ = pg([(20, 100), (3, 912, 40)], long_query_seconds=60)
    assert result.status is Status.WARN
    assert "3 queries running > 60 s (longest 912 s)" in result.detail
    assert "40 sessions waiting on locks" in result.detail


def test_postgres_cannot_connect() -> None:
    def refuse(_: str) -> Any:
        raise ConnectionError("connection refused")

    result = PostgresCheck(dsn="x", connect=refuse).run()
    assert result.status is Status.FAIL
    assert "connection refused" in result.detail


def test_postgres_without_psycopg(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "psycopg", None)  # makes `import psycopg` fail
    result = PostgresCheck(dsn="x").run()
    assert result.status is Status.FAIL
    assert "odoo-sentinel[postgres]" in result.detail


# --- runner --------------------------------------------------------------------


def test_crashing_check_does_not_hide_the_others(listening_port: int) -> None:
    class Boom:
        name = "boom"

        def run(self) -> CheckResult:
            raise RuntimeError("bug")

    results = run_checks([Boom(), TcpCheck("gevent", "127.0.0.1", listening_port)])
    assert results[0].status is Status.FAIL
    assert "check crashed" in results[0].detail
    assert results[1].status is Status.OK


def test_status_order_and_icons() -> None:
    assert max(Status) is Status.FAIL
    assert {s.icon for s in Status} == {"✅", "⚠️", "🔴"}
