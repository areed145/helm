"""The connection to Relay, and the outbox that makes publishing reliable.

Every change Helm makes is written to its ``helm_events`` table in the same transaction as the change. The
outbox pump then publishes unsent rows through Relay, in order, and marks them sent, so an event is never lost when
NATS is down and never published for a change that rolled back. The same table is each record's history.

``RelayBus`` talks to a real NATS through ``relay.client``. ``MemoryBus`` keeps everything in-process, for tests and
for running Helm alone (see the "every piece runs alone" rule).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from importlib.resources import as_file, files
from typing import Any, Protocol

from relay import Envelope, Kind, Registry, Relay, Source, SubjectError, ValidationFailed, matches, new_id

from .db import Database, dumps, iso, loads, now, parse_time

log = logging.getLogger("helm.bus")

DROPPED = "dropped: "  # starts the error of a refused event that isn't sent again

Handler = Callable[[Envelope], Awaitable[None]]

def _causation(causation: str | None) -> dict[str, str]:
    """``causation`` as a keyword, when the installed relay-bus has the field (older ones forbid unknown fields)."""
    return {"causation": causation} if causation and "causation" in Envelope.model_fields else {}

EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS helm_events (
  seq         {serial},
  id          TEXT NOT NULL UNIQUE,
  kind        TEXT NOT NULL,
  ref         TEXT NOT NULL,
  entities    TEXT NOT NULL DEFAULT '[]',
  correlation TEXT,
  causation   TEXT,
  actor       TEXT,
  data        TEXT NOT NULL DEFAULT '{}',
  at          TEXT NOT NULL,
  sent        TEXT,
  error       TEXT
);
CREATE INDEX IF NOT EXISTS helm_events_ref ON helm_events (ref);
CREATE INDEX IF NOT EXISTS helm_events_unsent ON helm_events (sent)
"""


def own_registry(paths: list[str] | None = None) -> Registry:
    """The kinds Helm checks what it sends against. Its own ship with it and win over the same kinds in ``paths``, so a
    folder left from an older version can't make it refuse its own events."""
    with as_file(files("helm").joinpath("kinds")) as own:
        return Registry.from_paths([*(paths or []), own])


class Bus(Protocol):
    site: str

    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def publish(self, kind: str, data: Any, *, entities: list[str], correlation: str | None,
                      eid: str | None = None, causation: str | None = None, at: datetime | None = None) -> None: ...
    async def consume(self, pattern: str, durable: str, handler: Handler) -> None: ...

    async def sites(self) -> list[dict[str, Any]]:
        """Each site's liveness as Relay's hub hears it: ``{site, status, last_seen, ...}``."""
        ...

    async def state(self, entity: str) -> list[dict[str, Any]] | None:
        """An entity's last values, as Relay's ``GET /api/state/<entity>`` has them. None when running without Relay."""
        ...

    @property
    def connected(self) -> bool: ...


class MemoryBus:
    """In-process bus: published envelopes are kept and handed to matching consumers. No NATS needed."""

    def __init__(self, service: str = "helm", site: str = "local") -> None:
        self.source = Source(service=service, site=site)
        self.site = site
        self.published: list[Envelope] = []
        self._consumers: list[tuple[str, Handler]] = []
        self.last: dict[str, list[dict[str, Any]]] | None = None  # what state() answers; None as when running alone
        self.site_status: list[dict[str, Any]] = []  # what sites() answers; empty when running alone

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    @property
    def connected(self) -> bool:
        return True

    async def publish(self, kind: str, data: Any, *, entities: list[str], correlation: str | None,
                      eid: str | None = None, causation: str | None = None, at: datetime | None = None) -> None:
        env = Envelope(source=self.source, kind=kind, data=data, entities=entities, correlation=correlation,
                       **_causation(causation))
        if eid:
            env.id = eid
        env.time = at or env.time
        await self.deliver(env)

    async def deliver(self, env: Envelope) -> None:
        """Hand an envelope to every matching consumer, as if it had arrived from Relay."""
        self.published.append(env)
        for pattern, handler in list(self._consumers):
            if matches(pattern, str(env.subject)):
                await handler(env)

    async def consume(self, pattern: str, durable: str, handler: Handler) -> None:
        self._consumers.append((pattern, handler))

    async def sites(self) -> list[dict[str, Any]]:
        return list(self.site_status)

    async def state(self, entity: str) -> list[dict[str, Any]] | None:
        return None if self.last is None else list(self.last.get(entity, []))


class RelayBus:
    """A real Relay connection. Consumers are durable, so Helm picks up where it left off after a restart."""

    def __init__(self, service: str, site: str, servers: list[str], *, registry_paths: list[str] | None = None,
                 connect_options: dict[str, Any] | None = None) -> None:
        self.relay = Relay(service, site, servers=servers, registry=own_registry(registry_paths),
                           connect_options=connect_options)
        self.site = site

    async def start(self) -> None:
        await self.relay.connect(wait=None)

    async def close(self) -> None:
        await self.relay.close()

    @property
    def connected(self) -> bool:
        return bool(self.relay.connected)

    async def publish(self, kind: str, data: Any, *, entities: list[str], correlation: str | None,
                      eid: str | None = None, causation: str | None = None, at: datetime | None = None) -> None:
        env = self.relay.envelope(kind, data, entities=entities, correlation=correlation, **_causation(causation))
        if eid:
            env.id = eid  # the outbox row's id: a re-send is stored once, and causation can name it
        env.time = at or env.time  # when it happened, however late it is sent
        await self.relay.publish_envelope(env)

    async def consume(self, pattern: str, durable: str, handler: Handler) -> None:
        await self.relay.consume(pattern, durable, handler)

    async def sites(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = await self.relay.sites()
        return out

    async def state(self, entity: str) -> list[dict[str, Any]] | None:
        out: list[dict[str, Any]] = await self.relay.state(entity)
        return out


class Outbox:
    """Writes events beside the change they describe, and publishes them through the bus in order."""

    def __init__(self, db: Database, bus: Bus, domain: str) -> None:
        self.db = db
        self.bus = bus
        self.domain = domain
        db.script(EVENTS_DDL)
        if db.dialect == "postgres":  # stores made before causation was recorded
            db.execute("ALTER TABLE helm_events ADD COLUMN IF NOT EXISTS causation TEXT")
        else:
            with contextlib.suppress(Exception):  # sqlite has no IF NOT EXISTS here; it fails when the column is there
                db.execute("ALTER TABLE helm_events ADD COLUMN causation TEXT")
        self._wake = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._step: tuple[int, str | None] = (-1, None)  # (transaction, the first event written in it)

    def _cause(self, eid: str, causation: str | None) -> str | None:
        """Relay's causation rule. The first event a step writes names the cause it was given (a person's step has
        none); the events after it in the same transaction name that first event."""
        tx, first = self._step
        if tx != self.db.tx:
            tx, first = self.db.tx, None
        self._step = (tx, first or eid)
        if causation:
            return causation
        return first

    def record(self, event: str, ref: str, data: dict[str, Any], *, entities: list[str] | None = None,
               correlation: str | None = None, actor: str | None = None, eid: str | None = None,
               causation: str | None = None) -> str:
        """Add one event in the caller's transaction. ``event`` is ``<kind>.<event>``, e.g. ``case.opened``. ``eid``
        fixes the envelope id, for an event whose id starts a correlation."""
        kind = f"{self.domain}.{event}"
        Kind.parse(kind)
        eid = eid or str(new_id())
        self.db.execute(
            "INSERT INTO helm_events (id, kind, ref, entities, correlation, causation, actor, data, at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (eid, kind, ref, dumps(entities or []), correlation, self._cause(eid, causation), actor, dumps(data), iso(now())),
        )
        self._wake.set()
        return eid

    def history(self, ref: str) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT * FROM helm_events WHERE ref = ? ORDER BY seq", (ref,))
        return [{"id": r["id"], "kind": r["kind"], "at": r["at"], "actor": r["actor"], "data": loads(r["data"]),
                 "sent": r["sent"] is not None and r["error"] is None, "error": r["error"]} for r in rows]

    def unsent(self) -> int:
        row = self.db.one("SELECT COUNT(*) AS n FROM helm_events WHERE sent IS NULL")
        return int(row["n"]) if row else 0

    def refused(self) -> int:
        """Events that failed a check on the way out, so nobody has heard them."""
        row = self.db.one("SELECT COUNT(*) AS n FROM helm_events WHERE error IS NOT NULL AND error NOT LIKE ?",
                          (DROPPED + "%",))
        return int(row["n"]) if row else 0

    def retry(self, resend: Callable[[str, dict[str, Any]], bool] = lambda kind, data: True) -> int:
        """Queue every refused event again, for a start: what refused it may be fixed. One that ``resend`` says no to,
        because it would mislead whoever hears it now, is dropped."""
        n = dropped = 0
        with self.db.transaction():
            for r in self.db.query("SELECT seq, kind, data, error FROM helm_events WHERE error IS NOT NULL "
                                   "AND error NOT LIKE ? ORDER BY seq", (DROPPED + "%",)):
                if resend(r["kind"], loads(r["data"])):
                    self.db.execute("UPDATE helm_events SET sent = NULL, error = NULL WHERE seq = ?", (r["seq"],))
                    n += 1
                else:
                    self.db.execute("UPDATE helm_events SET error = ? WHERE seq = ?", (DROPPED + r["error"], r["seq"]))
                    dropped += 1
        if n or dropped:
            log.warning("outbox: trying %d refused event(s) again, and leaving out %d that no longer hold", n, dropped)
            self._wake.set()
        return n

    async def flush(self) -> int:
        """Publish every unsent event, oldest first. Stops at the first failure and tries again later."""
        n = 0
        rows = self.db.query("SELECT * FROM helm_events WHERE sent IS NULL ORDER BY seq LIMIT 500")
        for r in rows:
            try:
                await self.bus.publish(r["kind"], loads(r["data"]), entities=loads(r["entities"]),
                                       correlation=r["correlation"], eid=r["id"], causation=r["causation"],
                                       at=parse_time(r["at"]))
            except (ValidationFailed, SubjectError) as e:  # park it until the next start, keep the rest moving
                log.error("outbox: %s refused by Relay: %s", r["kind"], e)
                self.db.execute("UPDATE helm_events SET sent = ?, error = ? WHERE seq = ?", (iso(now()), str(e), r["seq"]))
                continue
            except Exception as e:  # NATS down, no stream yet: keep the row and retry
                log.warning("outbox: %s not sent yet (%s)", r["kind"], e)
                break
            self.db.execute("UPDATE helm_events SET sent = ? WHERE seq = ?", (iso(now()), r["seq"]))
            n += 1
        return n

    async def run(self, interval: float = 2.0) -> None:
        while True:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), interval)
            self._wake.clear()
            await self.flush()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run(), name="helm-outbox")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        await self.flush()
