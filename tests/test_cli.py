from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from conftest import FakeClient, message

from odoo_sentinel import __version__, cli
from odoo_sentinel.alerting import Alerter
from odoo_sentinel.config import load_config


def write_config(
    tmp_path: Path, port: int, telegram: bool = False, chat_ids: str = "[111]"
) -> Path:
    text = (
        f'[sentinel]\nhostname = "vps-test"\nstate_file = "{tmp_path / "state.json"}"\n'
        f'[[checks.tcp]]\nname = "gevent"\nhost = "127.0.0.1"\nport = {port}\ntimeout = 2\n'
    )
    if telegram:
        text += f"[telegram]\nchat_ids = {chat_ids}\n"
    path = tmp_path / "sentinel.toml"
    path.write_text(text)
    return path


@pytest.fixture
def fake_telegram(monkeypatch: pytest.MonkeyPatch) -> FakeClient:
    monkeypatch.setenv("SENTINEL_TELEGRAM_TOKEN", "123:abc")
    fake = FakeClient()
    monkeypatch.setattr(cli, "TelegramClient", lambda token: fake)
    return fake


def test_check_ok(tmp_path: Path, listening_port: int, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["check", "-c", str(write_config(tmp_path, listening_port))]) == 0
    assert capsys.readouterr().out.startswith("OK   gevent: 127.0.0.1")


def test_check_fail_exit_code(
    tmp_path: Path, closed_port: int, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["check", "-c", str(write_config(tmp_path, closed_port))]) == 1
    assert "FAIL gevent" in capsys.readouterr().out
    assert (tmp_path / "state.json").exists()


def test_check_no_alerts_leaves_no_state(tmp_path: Path, closed_port: int) -> None:
    assert cli.main(["check", "--no-alerts", "-c", str(write_config(tmp_path, closed_port))]) == 1
    assert not (tmp_path / "state.json").exists()


def test_config_error_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["check", "-c", str(tmp_path / "missing.toml")]) == 2
    assert "config error" in capsys.readouterr().err


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert __version__ in capsys.readouterr().out


def test_alert_sent_once(tmp_path: Path, closed_port: int, fake_telegram: FakeClient) -> None:
    config = str(write_config(tmp_path, closed_port, telegram=True))
    cli.main(["check", "-c", config])
    cli.main(["check", "-c", config])
    assert len(fake_telegram.sent) == 1
    chat_id, text = fake_telegram.sent[0]
    assert chat_id == 111
    assert "<b>vps-test</b>" in text
    assert "🔴 <b>gevent</b>" in text


def test_undelivered_alert_is_resent(
    tmp_path: Path, closed_port: int, fake_telegram: FakeClient
) -> None:
    config = str(write_config(tmp_path, closed_port, telegram=True))
    fake_telegram.fail = True
    cli.main(["check", "-c", config])
    assert not (tmp_path / "state.json").exists()
    fake_telegram.fail = False
    cli.main(["check", "-c", config])
    assert len(fake_telegram.sent) == 1


def test_one_broken_chat_does_not_flood_the_others(
    tmp_path: Path, closed_port: int, fake_telegram: FakeClient
) -> None:
    config = str(write_config(tmp_path, closed_port, telegram=True, chat_ids="[111, 222]"))
    fake_telegram.broken_chats = {222}
    for _ in range(3):
        cli.main(["check", "-c", config])
    assert [chat for chat, _ in fake_telegram.sent] == [111]


def test_test_telegram_reports_partial_delivery(
    tmp_path: Path,
    listening_port: int,
    fake_telegram: FakeClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = str(write_config(tmp_path, listening_port, telegram=True, chat_ids="[111, 222]"))
    fake_telegram.broken_chats = {222}
    assert cli.main(["test-telegram", "-c", config]) == 1
    assert "sent to 1 of 2 chat(s)" in capsys.readouterr().out


def test_test_telegram(
    tmp_path: Path,
    listening_port: int,
    fake_telegram: FakeClient,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = str(write_config(tmp_path, listening_port, telegram=True))
    assert cli.main(["test-telegram", "-c", config]) == 0
    assert "Test message" in fake_telegram.sent[0][1]
    fake_telegram.fail = True
    assert cli.main(["test-telegram", "-c", config]) == 1


def test_test_telegram_without_section(tmp_path: Path, listening_port: int) -> None:
    assert cli.main(["test-telegram", "-c", str(write_config(tmp_path, listening_port))]) == 2


def counter(n: int) -> Any:
    calls = iter(range(n + 1))
    return lambda: next(calls) < n


def test_serve_checks_and_answers_commands(
    tmp_path: Path, closed_port: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SENTINEL_TELEGRAM_TOKEN", "123:abc")
    cfg = load_config(write_config(tmp_path, closed_port, telegram=True))
    client = FakeClient([message(1, 111, "/ping")])
    alerter = Alerter(cfg.state_file, cfg.cooldown_seconds)
    cli.serve(cfg, alerter, client, should_continue=counter(2))  # type: ignore[arg-type]
    texts = [text for _, text in client.sent]
    # skip_pending swallowed the old /ping; the alert went out once
    assert len(texts) == 1
    assert "gevent" in texts[0]


def test_serve_without_telegram_sleeps(tmp_path: Path, listening_port: int) -> None:
    cfg = load_config(write_config(tmp_path, listening_port))
    sleeps: list[float] = []
    alerter = Alerter(cfg.state_file, cfg.cooldown_seconds)
    cli.serve(cfg, alerter, None, should_continue=counter(1), sleep=sleeps.append)
    assert sleeps == [60]
