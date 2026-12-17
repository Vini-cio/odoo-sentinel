# Changelog

## 0.2.0

### Fixed

- With several chats, one broken chat (bot removed from a group, blocked by a
  user) made every run resend the alert to the chats that had received it.
  An alert now counts as delivered when at least one chat accepted it.
- The nightly `pg_dump` (and `pg_restore`) of a large database was reported
  as a long-running query. Both are excluded from that metric; they still
  count for lock waits.
- "1 queries" / "1 sessions" in PostgreSQL details.

### Added

- `[[checks.backup]]` `pattern` accepts a list: each kind of file must be
  fresh, so a recent database dump no longer hides a stale filestore archive.
- `test-telegram` reports how many chats received the message.

## 0.1.0

First release: HTTP / tenant, TCP, disk, memory, backup and PostgreSQL
checks; Telegram alerts with reminders, escalation and recovery; `/status`
and `/ping` commands.
