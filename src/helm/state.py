"""Current equipment state, as Relay last reported it, for the ``state`` interlock.

Helm reads the state events a bridge publishes (such as Home Assistant's ``ha.state.changed``) from the subjects in
``state.subjects``, through a durable consumer that starts from everything Relay still holds, and keeps the newest
state of each entity in ``helm_state``. Each is stored under the Lattice ids on the envelope and under the
equipment's own name (the event's ``entity_id``), so an interlock can name either::

    state:
      subjects: ["ha.lake.state.changed"]

Reading state is all Helm does with these events; deciding that something should change because of them belongs to
Sigint, Dispatch and Seer.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field
from relay import Envelope

from .db import Database, dumps, iso, loads, now, parse_time
from .settings import Model

DDL = """
CREATE TABLE IF NOT EXISTS helm_state (
  entity     TEXT PRIMARY KEY,
  state      TEXT,
  attributes TEXT NOT NULL DEFAULT '{}',
  source     TEXT,
  at         TEXT NOT NULL,
  seen       TEXT NOT NULL
)
"""


class StateConfig(Model):
    subjects: list[str] = Field(default_factory=list, description="Relay subjects carrying state events")
    durable: str = "helm-state"
    # The first time Helm starts, read every state event Relay still holds ("all"), so a door that last changed
    # last week has a known state; "new" starts empty. Afterwards the durable consumer resumes where it stopped.
    deliver: Literal["all", "new"] = "all"


class EntityState(BaseModel):
    entity: str
    state: str | None
    attributes: dict[str, Any] = Field(default_factory=dict)
    source: str | None = None
    at: datetime = Field(description="When the equipment reported it")
    seen: datetime = Field(description="When Helm received it")


def read_event(env: Envelope) -> tuple[list[str], str | None, dict[str, Any]] | None:
    """The keys, state and attributes in one state event, or ``None`` if it isn't one.

    Understands Home Assistant's ``state_changed`` shape (``entity_id`` and ``new_state``) and a flat
    ``{"entity_id": ..., "state": ..., "attributes": {...}}``.
    """
    data = env.data if isinstance(env.data, dict) else {}
    keys = list(env.entities)
    if isinstance(data.get("entity_id"), str):
        keys.append(data["entity_id"])
    if not keys:
        return None
    if "new_state" in data:
        new = data["new_state"]
        if not isinstance(new, dict):  # the entity was removed: its state is no longer known
            return keys, None, {}
        return keys, _text(new.get("state")), dict(new.get("attributes") or {})
    if "state" in data:
        return keys, _text(data["state"]), dict(data.get("attributes") or {})
    return None


def _text(v: Any) -> str | None:
    return None if v is None else str(v)


class StateStore:
    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    async def handle(self, env: Envelope) -> None:
        """A bus handler: keep the state an event carries, unless a newer one is already stored."""
        self.update(env)

    def update(self, env: Envelope) -> int:
        found = read_event(env)
        if found is None:
            return 0
        keys, state, attributes = found
        at, seen, n = iso(env.time), iso(now()), 0
        with self.db.transaction():
            for key in keys:
                row = self.db.one("SELECT at FROM helm_state WHERE entity = ?", (key,))
                if row is None:
                    self.db.execute("INSERT INTO helm_state (entity, state, attributes, source, at, seen) "
                                    "VALUES (?, ?, ?, ?, ?, ?)", (key, state, dumps(attributes), str(env.source), at, seen))
                elif (stored := parse_time(row["at"])) is None or stored <= env.time:
                    self.db.execute("UPDATE helm_state SET state = ?, attributes = ?, source = ?, at = ?, seen = ? "
                                    "WHERE entity = ?", (state, dumps(attributes), str(env.source), at, seen, key))
                else:
                    continue
                n += 1
        return n

    def get(self, entity: str) -> EntityState | None:
        r = self.db.one("SELECT * FROM helm_state WHERE entity = ?", (entity,))
        return self._row(r) if r else None

    def all(self, limit: int = 1000) -> list[EntityState]:
        return [self._row(r) for r in self.db.query("SELECT * FROM helm_state ORDER BY entity LIMIT ?", (limit,))]

    def count(self) -> int:
        row = self.db.one("SELECT COUNT(*) AS n FROM helm_state")
        return int(row["n"]) if row else 0

    @staticmethod
    def _row(r: dict[str, Any]) -> EntityState:
        return EntityState(entity=r["entity"], state=r["state"], attributes=loads(r["attributes"]), source=r["source"],
                           at=parse_time(r["at"]), seen=parse_time(r["seen"]))
