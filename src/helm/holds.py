"""Holds: a person's "stop" on one waiting command, on one entity or on a whole site, until an approver lifts it.

Calling one is cheap: any person may, and needs no reason. Lifting one takes a reason and someone who may approve. A
hold never decides a command. A waiting command keeps waiting, and its approval window keeps running.

A hold for work on equipment is stricter at both ends (relay#345). It is on what is part of the target too, and it is
lifted by the person who placed it. Anyone else has to say that they override it, and an event tells whose it was.
Where a policy says what a ``restart`` takes, it takes two others to override one, and the hold stops a start of what the
equipment is part of and of what feeds it (areed145/relay#866).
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


EVERYWHERE = "*"  # the site of a hold on everything, also at a site that this Helm hears of later


@dataclass
class Held:
    """What stops a command now, and which holds were looked at to say so."""

    holds: list[Hold] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)


def on(hold: Hold, cmd: Command) -> bool:
    """Whether a hold is on this command by its id or its target's. Whether a site's is, or one for work on something the
    target is part of, takes asking Lattice."""
    return hold.command_id == cmd.id if hold.command_id else hold.target is not None and hold.target == cmd.target


def cause(hold: Hold) -> str:
    place = "everything" if hold.site == EVERYWHERE else f"everything at {hold.site}"
    what = "this command" if hold.command_id else hold.target or place
    return f"{what} is on hold by {hold.by}" + (" for work on it" if hold.for_work else "") + (
        f": {hold.reason}" if hold.reason else "")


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

    def keep(self, hold: Hold) -> bool:
        """Write down what changed about a hold that is still on. False when it was lifted meanwhile."""
        return bool(self.db.execute("UPDATE helm_holds SET body = ? WHERE id = ? AND lifted IS NULL",
                                    (dumps(hold.model_dump(mode="json")), hold.id)))

    def since(self, at: str) -> list[Hold]:
        """The holds on an entity or a site that are on now, or were at some time after ``at``."""
        rows = self.db.query("SELECT body FROM helm_holds WHERE command_id IS NULL AND (lifted IS NULL OR lifted >= ?)", (at,))
        return [Hold.model_validate(loads(r["body"])) for r in rows]

    def lift(self, hold: Hold) -> bool:
        """False when someone else lifted it first."""
        return bool(
            self.db.execute(
                "UPDATE helm_holds SET body = ?, lifted = ? WHERE id = ? AND lifted IS NULL",
                (dumps(hold.model_dump(mode="json")), iso(hold.lifted_at), hold.id),
            )
        )


def new_hold(by: str, by_id: str | None, reason: str, command_id: str | None, target: str | None, site: str | None,
             for_work: bool) -> Hold:
    return Hold(id=f"hold_{new_id()}", command_id=command_id, target=target, site=site, for_work=for_work,
                by=by, by_id=by_id, reason=reason, at=now())
