# Design decisions

## Scope: why not Prometheus + Grafana + Alertmanager?

For a fleet, that is the right answer. For one or two VPS serving small
clients, it is three more services to run, secure, update and monitor, on a
machine where every 200 MB of RAM is an Odoo worker. The sentinel covers the
failures that actually happened on such a server, sends them where the
operator already is (Telegram), and costs one Python process with no
dependencies.

When the setup outgrows it, the checks are the same ideas you would write as
Prometheus alert rules.

## Alert fatigue is the main bug of naive monitoring

A cron script that sends a message whenever a check fails will send the same
message 12 times per hour. After a day people mute the chat, and then the
real incident is missed.

The alerter keeps a small state machine per check, persisted as JSON:

| From | To | Message |
|------|----|---------|
| OK | WARN/FAIL | **new** alert |
| WARN | FAIL | **escalated**, immediately |
| FAIL | WARN | none (improving) |
| WARN/FAIL | same, cooldown elapsed | **reminder** with duration |
| WARN/FAIL | OK | **recovered** with downtime |

The recovery message matters as much as the alert: without it, whoever got
the alert has to log in to find out whether it is still broken.

## Commit after delivery

`Alerter.evaluate()` computes notifications and the next state but does not
save it. The CLI calls `commit()` only after Telegram accepted the message.
If Telegram or the network is down, the next run sees the old state and
produces the same alert again. A naive implementation records "alerted"
first and silently loses the alert.

With several chats, "accepted" means *at least one* chat got it. Requiring
all of them looks safer but floods the chats that work: when one chat is
permanently gone (bot removed from a group, blocked by a user), every run
would resend the alert to everybody else. The broken chat is logged as an
error on every attempt, and `test-telegram` exits 1 until it is fixed.

The state file is written to a temp file and moved with `os.replace`, so a
crash or full disk never leaves a half-written JSON. An unreadable state
file is logged and ignored: worst case, an alert is sent twice.

## Checks are plain objects with injectable edges

Each check is a dataclass with `run() -> CheckResult`. Clock, filesystem
paths, `disk_usage` and the database `connect` function are parameters, so
the test suite covers slow responses, stale backups and long-running
queries without sleeping, without root and without a database. A check
that raises is reported as FAIL by the runner instead of killing the
others.

PostgreSQL is still tested for real in CI (a service container), because
SQL against `pg_stat_activity` is exactly what mocks cannot validate. That
test runs a slow query next to an equally slow session named `pg_dump` and
expects only the first one to be reported: the nightly backup of a large
database is long by design and must not raise a warning every night.

## No runtime dependencies

`urllib`, `tomllib`, `json`, `socket`: the standard library covers HTTP,
config and the Telegram Bot API. Fewer dependencies means nothing to patch
on the server and nothing to break on a Python upgrade. `psycopg` is an
optional extra, imported only by the PostgreSQL check.

## Secrets and the bot token

- The config file names environment variables (`token_env`, `dsn_env`) and
  never holds secrets, so it can be versioned or shared.
- The token is part of every Bot API URL. Errors are redacted and re-raised
  `from None`, so it does not appear in logs or chained tracebacks.
- Commands are answered only for configured chat ids. A bot is public:
  anyone can message it, and `/status` reveals hostnames, tenants and disk
  usage.
- On start the bot skips pending updates, so commands sent while it was
  down do not trigger a burst of replies.

## Long polling instead of a webhook

A webhook needs a public HTTPS endpoint, a certificate and a port open on
the monitored server. Long polling (`getUpdates` with a timeout) needs only
outbound HTTPS and doubles as a connectivity check. Trade-off: only one
process per bot token can poll (Telegram answers 409 to the second one), so
use one bot per server.

## Strict config validation

Unknown keys, wrong types (`port = true` is rejected even though `bool` is
an `int` in Python), inverted thresholds and duplicate names are errors. A
typo in a monitoring config otherwise produces a check that silently never
fires, which is worse than no check.
