# odoo-sentinel

[![CI](https://github.com/Vini-cio/odoo-sentinel/actions/workflows/ci.yml/badge.svg)](https://github.com/Vini-cio/odoo-sentinel/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB)
![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)
![License: MIT](https://img.shields.io/badge/license-MIT-blue)

Health checks and **Telegram alerts** for self-hosted Odoo servers, designed for
the small VPS that runs a handful of clients and has nobody watching dashboards.

<p>
  <img src="docs/telegram-outage.png" width="49%" alt="Odoo goes down: one alert, a reminder after the cooldown, then a recovery message with the downtime">
  <img src="docs/telegram-incident.png" width="49%" alt="A stale filestore backup and PostgreSQL lock waits, /status in the middle of the incident, each check recovering on its own">
</p>

<sub>Real messages from a session against
[odoo-multitenant-stack](https://github.com/Vini-cio/odoo-multitenant-stack)
running in Docker, with the sentinel on the same network. Left: Odoo stopped
for two minutes. Right: one tenant's filestore archive 30 h old while three
sessions wait on a row lock; then the backup runs and the lock is released.
The messages were captured at the Telegram client and laid out as a chat.</sub>

It grew out of a shell script I ran from cron for a multi-tenant Odoo setup. The
script told me *something* was wrong; it did not say when it was fixed, repeated
itself every five minutes, and stayed silent when Telegram was unreachable. This
is the rewrite as a tested Python package.

## What it checks

| Check | Catches |
|-------|---------|
| `tenants` / `http` | a tenant's `/web/health` down, 5xx, or slow |
| `tcp` | Odoo's **gevent port** (8072) dead: POS / kitchen screens stop refreshing while every normal page still loads |
| `disk` | disk filling up (filestore, logs, local backups) |
| `memory` | RAM pressure before the OOM killer picks Odoo or PostgreSQL |
| `backup` | newest backup too old or empty, **per tenant**, for every kind of file (database dump *and* filestore archive) |
| `postgres` | connections near `max_connections`, long-running queries (the nightly `pg_dump` excluded), sessions waiting on locks (what a bot hammering `website_visitor` looks like) |

## How it alerts

- **One message when something breaks**, not one every run.
- **Reminder** while it stays broken (`cooldown_minutes`), **immediately** if it gets worse (WARN → FAIL).
- **Recovery message** with the downtime.
- **No lost alerts:** state is saved only after Telegram accepted the message, so
  an alert that failed to send is retried on the next run. With several chats,
  one broken chat does not make the others receive the same alert every run.
- Telegram rate limits (`429 retry_after`) are honoured.

## Telegram commands

`/status` runs every check now and replies with the report, `/ping` answers if the
sentinel is alive. Only the chat ids in the config are answered; messages from
anyone else are ignored and logged.

## Install

Python 3.11+, no runtime dependencies (stdlib only). The PostgreSQL check
needs the optional `psycopg` extra.

```bash
python3 -m venv /opt/odoo-sentinel/venv
/opt/odoo-sentinel/venv/bin/pip install "odoo-sentinel[postgres] @ git+https://github.com/Vini-cio/odoo-sentinel"
```

## Configure

1. Create a bot with [@BotFather](https://t.me/BotFather) and get your chat id
   (send a message to the bot, then open `https://api.telegram.org/bot<TOKEN>/getUpdates`).
2. Copy [`sentinel.example.toml`](sentinel.example.toml) to `/etc/odoo-sentinel/sentinel.toml`
   and adapt it.
3. Put the secrets in the environment, never in the TOML file
   ([`deploy/env.example`](deploy/env.example)):

```bash
SENTINEL_TELEGRAM_TOKEN=123456:ABC...
SENTINEL_PG_DSN=postgresql://sentinel:***@127.0.0.1:5432/postgres
```

The PostgreSQL role only needs `pg_monitor`:

```sql
CREATE ROLE sentinel LOGIN PASSWORD '...' IN ROLE pg_monitor;
```

Config validation is strict: an unknown key or a missing environment variable
stops the program with a clear message instead of silently skipping a check.

## Run

```bash
odoo-sentinel test-telegram -c sentinel.toml     # check token and chat ids
odoo-sentinel check -c sentinel.toml             # run once, print, alert; exit 1 on FAIL
odoo-sentinel check --no-alerts -c sentinel.toml # just print
odoo-sentinel run -c sentinel.toml               # daemon: checks + /status commands
```

The same checks from a terminal, during and after the incident above (exit
code 1 when something fails, for cron or scripts):

![odoo-sentinel check output while a backup is stale and PostgreSQL sessions wait on locks, then all OK](docs/check.png)

**As a service** (recommended, enables commands): [`deploy/odoo-sentinel.service`](deploy/odoo-sentinel.service)

```bash
sudo useradd --system --no-create-home odoo-sentinel
sudo cp deploy/odoo-sentinel.service /etc/systemd/system/
sudo systemctl enable --now odoo-sentinel
journalctl -u odoo-sentinel -f
```

**From cron** (alerts only, no commands):

```cron
*/5 * * * * . /etc/odoo-sentinel/env && /opt/odoo-sentinel/venv/bin/odoo-sentinel check -c /etc/odoo-sentinel/sentinel.toml >/dev/null
```

## With odoo-multitenant-stack

Works with [odoo-multitenant-stack](https://github.com/Vini-cio/odoo-multitenant-stack):

- `[checks.tenants]` with `url = "https://{tenant}.your-domain.com/web/health"`
- `[[checks.backup]]` on its `backups/` folder with `per_subdirectory = true` and
  `pattern = ["*.dump", "*.filestore.tar.gz"]`
- That stack does not publish ports 8072 and 5432 to the host. To use the `tcp`
  and `postgres` checks, publish them on `127.0.0.1` only (`"127.0.0.1:8072:8072"`).

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev,postgres]"
.venv/bin/pytest --cov          # unit tests, no network needed
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy
```

CI runs lint + `mypy --strict`, the test suite on Python 3.11–3.13, an
integration test against a real PostgreSQL, and builds and installs the wheel.

Design decisions: [docs/DESIGN.md](docs/DESIGN.md).

## License

MIT. Author: **Antony Pineda**, Odoo technical consultant & developer.
