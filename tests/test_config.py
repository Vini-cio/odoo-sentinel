from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest

from odoo_sentinel.checks import (
    BackupCheck,
    DiskCheck,
    HttpCheck,
    MemoryCheck,
    PostgresCheck,
    TcpCheck,
)
from odoo_sentinel.config import ConfigError, load_config, parse_config

EXAMPLE = Path(__file__).parents[1] / "sentinel.example.toml"
ENV = {"SENTINEL_TELEGRAM_TOKEN": "123:abc", "SENTINEL_PG_DSN": "postgresql://sentinel@db/postgres"}
MINIMAL = '[[checks.tcp]]\nhost = "127.0.0.1"\nport = 8072\n'


def parse(text: str, env: dict[str, str] | None = None) -> Any:
    return parse_config(tomllib.loads(text), ENV if env is None else env)


def test_example_config_is_valid() -> None:
    cfg = load_config(EXAMPLE, env=ENV)
    assert [type(c) for c in cfg.checks] == [
        HttpCheck,
        HttpCheck,
        HttpCheck,
        TcpCheck,
        DiskCheck,
        MemoryCheck,
        BackupCheck,
        PostgresCheck,
    ]
    tenants = cfg.checks[:2]
    assert [(c.name, c.url) for c in tenants if isinstance(c, HttpCheck)] == [
        ("acme", "https://acme.example.com/web/health"),
        ("bakery", "https://bakery.example.com/web/health"),
    ]
    assert cfg.telegram is not None
    assert cfg.telegram.token == "123:abc"
    assert cfg.telegram.chat_ids == (123456789,)
    assert cfg.cooldown_seconds == 1800
    assert cfg.state_file == Path("/var/lib/odoo-sentinel/state.json")
    backup = cfg.checks[6]
    assert isinstance(backup, BackupCheck)
    assert backup.patterns == ("*.dump", "*.filestore.tar.gz")


@pytest.mark.parametrize("pattern", ["[]", '[""]', "[1]", "3"])
def test_invalid_backup_pattern(pattern: str) -> None:
    with pytest.raises(ConfigError, match="pattern"):
        parse(f'[[checks.backup]]\ndirectory = "/tmp"\npattern = {pattern}\n')


def test_defaults() -> None:
    cfg = parse(MINIMAL)
    assert cfg.telegram is None
    assert cfg.interval_seconds == 60
    assert cfg.checks[0].name == "tcp 127.0.0.1:8072"
    assert cfg.state_file.name == "state.json"
    assert "~" not in str(cfg.state_file)


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("", "no checks configured"),
        (MINIMAL + "[telegram]\nchat_ids = [1]\n", "SENTINEL_TELEGRAM_TOKEN is not set"),
        (MINIMAL + '[telegram]\nchat_ids = ["me"]\n', "non-empty list of integers"),
        (MINIMAL + "[telegram]\nchat_ids = []\n", "non-empty list of integers"),
        ('[[checks.http]]\nurll = "https://x"\n', "unknown key(s): urll"),
        ('[[checks.http]]\nurl = "ftp://x"\n', "must start with http"),
        ("[[checks.disk]]\nwarn_percent = 95\nfail_percent = 90\n", "warn_percent < fail_percent"),
        ('[[checks.tcp]]\nhost = "h"\nport = true\n', "'port' must be int"),
        ('[[checks.tcp]]\nhost = "h"\nport = 70000\n', "port out of range"),
        ('[[checks.tcp]]\nhost = "h"\n', "missing 'port'"),
        (MINIMAL + MINIMAL, "duplicate check names"),
        ('[checks.tenants]\nurl = "https://x.com"\nnames = ["a"]\n', "must contain {tenant}"),
        ('[checks.tenants]\nurl = "https://{tenant}.x.com"\nnames = []\n', "non-empty list"),
        ("[[checks.postgres]]\n", "SENTINEL_PG_DSN is not set"),
        ('[[checks.backup]]\ndirectory = "/b"\nmax_age_hours = 0\n', "max_age_hours must be > 0"),
        ("[sentinel]\ninterval_seconds = 1\n" + MINIMAL, "interval_seconds must be >= 10"),
        ("[sentinel]\ncooldown_minutes = 0\n" + MINIMAL, "cooldown_minutes must be > 0"),
        ("[sentinel]\nbogus = 1\n" + MINIMAL, "unknown key(s): bogus"),
        ("checks = 3\n", "'checks' must be a table"),
        ("telegram = 3\n" + MINIMAL, "[telegram] must be a table"),
        ("[checks]\ndisk = 3\n", "must be a table or an array of tables"),
        ("[extra]\n" + MINIMAL, "unknown key(s): extra"),
    ],
)
def test_invalid_configs(text: str, error: str) -> None:
    env = {} if "is not set" in error else None
    with pytest.raises(ConfigError) as info:
        parse(text, env)
    assert error in str(info.value)


def test_single_table_is_accepted_for_arrays() -> None:
    cfg = parse('[checks.disk]\npath = "/data"\n')
    assert cfg.checks[0].name == "disk /data"


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")


def test_invalid_toml(tmp_path: Path) -> None:
    path = tmp_path / "bad.toml"
    path.write_text("[checks\n")
    with pytest.raises(ConfigError, match=r"bad\.toml"):
        load_config(path)


def test_token_comes_from_custom_env_var() -> None:
    cfg = parse(MINIMAL + '[telegram]\ntoken_env = "MY_TOKEN"\nchat_ids = [1]\n', {"MY_TOKEN": "t"})
    assert cfg.telegram.token == "t"
