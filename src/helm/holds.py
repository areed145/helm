"""Holds: a person's "stop" on one waiting command, on one entity or on a whole site, until an approver lifts it.

Calling one is cheap: any person may, and needs no reason. Lifting one takes a reason and someone who may approve. A
hold never decides a command. A waiting command keeps waiting, and its approval window keeps running.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from relay import new_id

from .db import Database, dumps, iso, loads, now
from .models import Command, Hold

DDL = """
CREATE TABLE IF NOT EXISTS helm_holds (
  id         TEXT PRIMARY KEY,
  command_id TEXT,
  body       TEXT NOT NULL,
  placed     TEXT NOT NULL,
  lifted     TEXT
);
CREATE INDEX IF NOT EXISTS helm_holds_lifted ON helm_holds (lifted, placed)
"""


@dataclass
class Held:
    """What stops a command now, and which holds were looked at to say so."""

    holds: list[Hold] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)


def on(hold: Hold, cmd: Command) -> bool:
    """Whether a hold on a command or an entity is on this one. Whether a site's is takes knowing where the target is."""
    return hold.command_id == cmd.id if hold.command_id else hold.target is not None and hold.target == cmd.target


def cause(hold: Hold) -> str:
    what = "this command" if hold.command_id else hold.target or f"everything at {hold.site}"
    return f"{what} is on hold by {hold.by}" + (f": {hold.reason}" if hold.reason else "")


class HoldStore:
    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def get(self, hold_id: str) -> Hold:
        r = self.db.one("SELECT body FROM helm_holds WHERE id = ?", (hold_id,))
        if r is None:
            raise LookupError(f"no hold {hold_id!r}")
        return Hold.model_validate(loads(r["body"]))

    def active(self) -> list[Hold]:
        """Newest first. A hold on a command ends with the command, however that ended."""
        rows = self.db.query(
            "SELECT h.body FROM helm_holds h LEFT JOIN helm_commands c ON c.id = h.command_id "
            "WHERE h.lifted IS NULL AND (h.command_id IS NULL OR c.state = 'pending') "
            "ORDER BY h.placed DESC, h.id DESC"
        )
        return [Hold.model_validate(loads(r["body"])) for r in rows]

    def all(self, limit: int) -> list[Hold]:
        rows = self.db.query("SELECT body FROM helm_holds ORDER BY placed DESC, id DESC LIMIT ?", (limit,))
        return [Hold.model_validate(loads(r["body"])) for r in rows]

    def add(self, hold: Hold) -> None:
        self.db.execute(
            "INSERT INTO helm_holds (id, command_id, body, placed) VALUES (?, ?, ?, ?)",
            (hold.id, hold.command_id, dumps(hold.model_dump(mode="json")), iso(hold.at)),
        )

    def lift(self, hold: Hold) -> bool:
        """False when someone else lifted it first."""
        return bool(
            self.db.execute(
                "UPDATE helm_holds SET body = ?, lifted = ? WHERE id = ? AND lifted IS NULL",
                (dumps(hold.model_dump(mode="json")), iso(hold.lifted_at), hold.id),
            )
        )


def new_hold(by: str, by_id: str | None, reason: str, command_id: str | None, target: str | None, site: str | None) -> Hold:
    return Hold(
        id=f"hold_{new_id()}", command_id=command_id, target=target, site=site, by=by, by_id=by_id, reason=reason, at=now()
    )
