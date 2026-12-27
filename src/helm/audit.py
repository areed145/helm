"""The audit log: one row per thing that happened to a command, chained by hash so an edit or a deletion shows.

Each row's hash is SHA-256 over the previous row's hash and the row's own fields. ``verify`` walks the chain. Rows
are only ever inserted; nothing in Helm updates or deletes them.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .db import Database, dumps, iso, loads, now

DDL = """
CREATE TABLE IF NOT EXISTS helm_audit (
  seq        {serial},
  command_id TEXT NOT NULL,
  at         TEXT NOT NULL,
  actor      TEXT NOT NULL,
  event      TEXT NOT NULL,
  detail     TEXT NOT NULL,
  prev       TEXT NOT NULL,
  hash       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS helm_audit_command ON helm_audit (command_id)
"""

GENESIS = "0" * 64


def _hash(prev: str, command_id: str, at: str, actor: str, event: str, detail: str) -> str:
    return hashlib.sha256("\x1f".join([prev, command_id, at, actor, event, detail]).encode()).hexdigest()


class AuditLog:
    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def append(self, command_id: str, actor: str, event: str, detail: dict[str, Any] | None = None) -> str:
        with self.db.transaction():
            if self.db.dialect == "postgres":  # one writer at a time until it commits, or two entries follow the same one
                self.db.execute("SELECT pg_advisory_xact_lock(hashtext('helm_audit'))")
            last = self.db.one("SELECT hash FROM helm_audit ORDER BY seq DESC LIMIT 1")
            prev = last["hash"] if last else GENESIS
            at, body = iso(now()) or "", dumps(detail or {})
            h = _hash(prev, command_id, at, actor, event, body)
            self.db.execute("INSERT INTO helm_audit (command_id, at, actor, event, detail, prev, hash) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)", (command_id, at, actor, event, body, prev, h))
        return h

    def entries(self, command_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        if command_id:
            rows = self.db.query("SELECT * FROM helm_audit WHERE command_id = ? ORDER BY seq", (command_id,))
        else:
            rows = list(reversed(self.db.query("SELECT * FROM helm_audit ORDER BY seq DESC LIMIT ?", (limit,))))
        return [{"seq": r["seq"], "command_id": r["command_id"], "at": r["at"], "actor": r["actor"],
                 "event": r["event"], "detail": loads(r["detail"]), "hash": r["hash"]} for r in rows]

    def verify(self) -> dict[str, Any]:
        """Walk the chain. ``ok`` is false at the first row whose hash doesn't follow from the rows before it."""
        prev, n = GENESIS, 0
        for r in self.db.query("SELECT * FROM helm_audit ORDER BY seq"):
            if r["prev"] != prev or _hash(prev, r["command_id"], r["at"], r["actor"], r["event"], r["detail"]) != r["hash"]:
                return {"ok": False, "rows": n, "broken_at": r["seq"]}
            prev, n = r["hash"], n + 1
        return {"ok": True, "rows": n, "head": prev}
