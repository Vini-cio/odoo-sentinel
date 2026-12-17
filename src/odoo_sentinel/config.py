"""Load and validate the TOML config.

Secrets (Telegram token, PostgreSQL DSN) are never read from the file: the
file only names the environment variable that holds them. The config can
then live in a repo or be pasted into a ticket without leaking anything.

Validation is strict on purpose: an unknown key is an error, because a typo
in a monitoring config ("fail_precent") silently disables the check you
think you have.
"""

from __future__ import annotations

import os
import socket
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .checks import BackupCheck, Check, DiskCheck, HttpCheck, MemoryCheck, PostgresCheck, TcpCheck

DEFAULT_STATE_FILE = "~/.local/state/odoo-sentinel/state.json"
_REQUIRED: Any = object()


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class TelegramConfig:
    token: str
    chat_ids: tuple[int, ...]


@dataclass(frozen=True)
class Config:
    hostname: str
    interval_seconds: int
    cooldown_seconds: float
    state_file: Path
    telegram: TelegramConfig | None
    checks: tuple[Check, ...]


def load_config(path: str | Path, env: Mapping[str, str] | None = None) -> Config:
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise ConfigError(f"{path} not found") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path}: {exc}") from None
    return parse_config(data, os.environ if env is None else env)


def parse_config(data: Mapping[str, Any], env: Mapping[str, str]) -> Config:
    _check_keys(data, {"sentinel", "telegram", "checks"}, "config")

    sentinel = _table(data, "sentinel", "config")
    where = "[sentinel]"
    _check_keys(sentinel, {"hostname", "interval_seconds", "cooldown_minutes", "state_file"}, where)
    interval = _get(sentinel, "interval_seconds", int, where, 60)
    if interval < 10:
        raise ConfigError(f"{where}: interval_seconds must be >= 10")
    cooldown = _get(sentinel, "cooldown_minutes", (int, float), where, 30)
    if cooldown <= 0:
        raise ConfigError(f"{where}: cooldown_minutes must be > 0")

    checks = _parse_checks(_table(data, "checks", "config"), env)
    if not checks:
        raise ConfigError("no checks configured: add at least one [[checks.*]] section")
    names = [c.name for c in checks]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise ConfigError(f"duplicate check names: {', '.join(duplicates)}")

    return Config(
        hostname=_get(sentinel, "hostname", str, where, socket.gethostname()),
        interval_seconds=interval,
        cooldown_seconds=float(cooldown) * 60,
        state_file=Path(_get(sentinel, "state_file", str, where, DEFAULT_STATE_FILE)).expanduser(),
        telegram=_parse_telegram(data.get("telegram"), env),
        checks=tuple(checks),
    )


def _parse_telegram(table: Any, env: Mapping[str, str]) -> TelegramConfig | None:
    if table is None:
        return None
    where = "[telegram]"
    if not isinstance(table, dict):
        raise ConfigError(f"{where} must be a table")
    _check_keys(table, {"token_env", "chat_ids"}, where)
    token_env = _get(table, "token_env", str, where, "SENTINEL_TELEGRAM_TOKEN")
    token = env.get(token_env, "")
    if not token:
        raise ConfigError(f"{where}: environment variable {token_env} is not set")
    chat_ids = _get(table, "chat_ids", list, where)
    if not chat_ids or not all(isinstance(c, int) and not isinstance(c, bool) for c in chat_ids):
        raise ConfigError(f"{where}: chat_ids must be a non-empty list of integers")
    return TelegramConfig(token=token, chat_ids=tuple(chat_ids))


def _parse_checks(table: Mapping[str, Any], env: Mapping[str, str]) -> list[Check]:
    _check_keys(
        table, {"tenants", "http", "tcp", "disk", "memory", "backup", "postgres"}, "[checks]"
    )
    checks: list[Check] = []

    if "tenants" in table:
        where = "[checks.tenants]"
        t = _table(table, "tenants", "checks")
        _check_keys(t, {"url", "names", "timeout", "slow_ms"}, where)
        template = _get(t, "url", str, where)
        if "{tenant}" not in template:
            raise ConfigError(f"{where}: url must contain {{tenant}}")
        tenants = _get(t, "names", list, where)
        if not tenants or not all(isinstance(n, str) for n in tenants):
            raise ConfigError(f"{where}: names must be a non-empty list of strings")
        for tenant in tenants:
            checks.append(
                HttpCheck(
                    name=tenant,
                    url=_http_url(template.replace("{tenant}", tenant), where),
                    timeout=float(_get(t, "timeout", (int, float), where, 10)),
                    slow_ms=_get(t, "slow_ms", int, where, 3000),
                )
            )

    for where, t in _tables(table, "http"):
        _check_keys(t, {"name", "url", "timeout", "slow_ms"}, where)
        url = _http_url(_get(t, "url", str, where), where)
        checks.append(
            HttpCheck(
                name=_get(t, "name", str, where, url),
                url=url,
                timeout=float(_get(t, "timeout", (int, float), where, 10)),
                slow_ms=_get(t, "slow_ms", int, where, 3000),
            )
        )

    for where, t in _tables(table, "tcp"):
        _check_keys(t, {"name", "host", "port", "timeout"}, where)
        host = _get(t, "host", str, where)
        port = _get(t, "port", int, where)
        if not 0 < port < 65536:
            raise ConfigError(f"{where}: port out of range")
        checks.append(
            TcpCheck(
                name=_get(t, "name", str, where, f"tcp {host}:{port}"),
                host=host,
                port=port,
                timeout=float(_get(t, "timeout", (int, float), where, 5)),
            )
        )

    for where, t in _tables(table, "disk"):
        _check_keys(t, {"name", "path", "warn_percent", "fail_percent"}, where)
        warn, fail = _thresholds(t, where, 80, 90)
        checks.append(
            DiskCheck(
                path=_get(t, "path", str, where, "/"),
                warn_percent=warn,
                fail_percent=fail,
                name=_get(t, "name", str, where, ""),
            )
        )

    if "memory" in table:
        where = "[checks.memory]"
        t = _table(table, "memory", "checks")
        _check_keys(t, {"name", "warn_percent", "fail_percent"}, where)
        warn, fail = _thresholds(t, where, 85, 95)
        checks.append(
            MemoryCheck(
                warn_percent=warn, fail_percent=fail, name=_get(t, "name", str, where, "memory")
            )
        )

    for where, t in _tables(table, "backup"):
        _check_keys(t, {"name", "directory", "pattern", "max_age_hours", "per_subdirectory"}, where)
        max_age = _get(t, "max_age_hours", (int, float), where, 26)
        if max_age <= 0:
            raise ConfigError(f"{where}: max_age_hours must be > 0")
        checks.append(
            BackupCheck(
                directory=Path(_get(t, "directory", str, where)).expanduser(),
                max_age_hours=float(max_age),
                pattern=_patterns(_get(t, "pattern", (str, list), where, "*.dump"), where),
                per_subdirectory=_get(t, "per_subdirectory", bool, where, False),
                name=_get(t, "name", str, where, "backups"),
            )
        )

    for where, t in _tables(table, "postgres"):
        _check_keys(t, {"name", "dsn_env", "max_connections_percent", "long_query_seconds"}, where)
        dsn_env = _get(t, "dsn_env", str, where, "SENTINEL_PG_DSN")
        dsn = env.get(dsn_env, "")
        if not dsn:
            raise ConfigError(f"{where}: environment variable {dsn_env} is not set")
        checks.append(
            PostgresCheck(
                dsn=dsn,
                name=_get(t, "name", str, where, "postgres"),
                max_connections_percent=float(
                    _get(t, "max_connections_percent", (int, float), where, 80)
                ),
                long_query_seconds=_get(t, "long_query_seconds", int, where, 300),
            )
        )

    return checks


# --- small validation helpers -------------------------------------------------


def _get(
    table: Mapping[str, Any],
    key: str,
    kind: type | tuple[type, ...],
    where: str,
    default: Any = _REQUIRED,
) -> Any:
    if key not in table:
        if default is _REQUIRED:
            raise ConfigError(f"{where}: missing '{key}'")
        return default
    value = table[key]
    # bool is a subclass of int in Python: `port = true` must not pass as 1.
    if (isinstance(value, bool) and kind is not bool) or not isinstance(value, kind):
        names = kind.__name__ if isinstance(kind, type) else " or ".join(k.__name__ for k in kind)
        raise ConfigError(f"{where}: '{key}' must be {names}, got {value!r}")
    return value


def _check_keys(table: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(unknown)}")


def _table(parent: Mapping[str, Any], key: str, where: str) -> Mapping[str, Any]:
    value = parent.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: '{key}' must be a table")
    return value


def _tables(parent: Mapping[str, Any], key: str) -> list[tuple[str, Mapping[str, Any]]]:
    """``[[checks.<key>]]`` array of tables (a single ``[checks.<key>]`` is accepted too)."""
    value = parent.get(key, [])
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise ConfigError(f"[[checks.{key}]] must be a table or an array of tables")
    return [(f"[[checks.{key}]] #{i}", t) for i, t in enumerate(value, 1)]


def _thresholds(
    table: Mapping[str, Any], where: str, warn: float, fail: float
) -> tuple[float, float]:
    w = float(_get(table, "warn_percent", (int, float), where, warn))
    f = float(_get(table, "fail_percent", (int, float), where, fail))
    if not 0 < w < f <= 100:
        raise ConfigError(f"{where}: need 0 < warn_percent < fail_percent <= 100")
    return w, f


def _patterns(value: str | list[Any], where: str) -> str | tuple[str, ...]:
    if isinstance(value, str):
        return value
    if not value or not all(isinstance(p, str) and p for p in value):
        raise ConfigError(f"{where}: pattern must be a string or a non-empty list of strings")
    return tuple(value)


def _http_url(url: str, where: str) -> str:
    if not url.startswith(("http://", "https://")):
        raise ConfigError(f"{where}: url must start with http:// or https://")
    return url
