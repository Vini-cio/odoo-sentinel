"""Runs PostgresCheck against a real server (CI starts one as a service)."""

from __future__ import annotations

import os

import pytest

from odoo_sentinel.checks import PostgresCheck, Status

DSN = os.environ.get("SENTINEL_TEST_PG_DSN")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DSN, reason="set SENTINEL_TEST_PG_DSN to run"),
]


def test_real_server_is_healthy() -> None:
    assert DSN
    result = PostgresCheck(dsn=DSN).run()
    assert result.status is Status.OK, result.detail
    assert "connections" in result.detail


def test_unreachable_server_fails() -> None:
    result = PostgresCheck(dsn="host=127.0.0.1 port=1 user=x connect_timeout=2").run()
    assert result.status is Status.FAIL
    assert "cannot connect" in result.detail


def test_backup_is_not_a_long_query() -> None:
    """A slow query is reported; pg_dump running just as long is not."""
    import threading
    import time

    import psycopg

    assert DSN

    def sleep_as(application_name: str) -> None:
        with psycopg.connect(DSN, application_name=application_name) as conn:
            conn.execute("SELECT pg_sleep(4)")

    threads = [threading.Thread(target=sleep_as, args=(n,)) for n in ("odoo", "pg_dump")]
    for t in threads:
        t.start()
    time.sleep(2.5)
    try:
        result = PostgresCheck(dsn=DSN, long_query_seconds=1).run()
    finally:
        for t in threads:
            t.join()
    assert result.status is Status.WARN, result.detail
    assert "1 query running > 1 s" in result.detail
