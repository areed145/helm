"""Helm's own message kinds, and what happens to an event its check refuses (#22)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from relay import ValidationFailed

from helm.app import create_app
from helm.bus import MemoryBus, Outbox, RelayBus
from helm.db import Database, now
from helm.service import HelmService

from .conftest import config

SETUP = {"site": "hewie", "by": "adam", "policies": ["pumps"], "routes": [], "people": []}


def test_an_old_kinds_folder_cant_make_helm_refuse_its_own_events(tmp_path: Path) -> None:
    (tmp_path / "control.yaml").write_text(
        "kinds:\n- {kind: control.command.requested, versions: {1: {type: object, required: [gone]}}}\n"
        "- {kind: other.thing.happened, versions: {1: {type: object}}}\n"
    )
    for paths in ([str(tmp_path)], None):
        bus = RelayBus("helm", "lake", [], registry_paths=paths)
        assert bus.relay.registry is not None
        bus.relay.check(bus.relay.envelope("control.setup.changed", SETUP))
        assert bus.relay.registry.get("control.command.requested").versions[1]["required"] != ["gone"]
        assert (bus.relay.registry.get("other.thing.happened") is not None) == bool(paths)


class Refusing(MemoryBus):
    """A bus whose registry doesn't know some kinds."""

    def __init__(self, *unknown: str) -> None:
        super().__init__("helm", "lake")
        self.unknown = set(unknown)

    async def publish(self, kind: str, data: Any, **kw: Any) -> None:
        if kind in self.unknown:
            raise ValidationFailed(kind, [f"kind {kind!r} is not registered"])
        await super().publish(kind, data, **kw)


async def restarted(db: Database) -> tuple[HelmService, list[str]]:
    """Helm started again on the same store with its kinds right, and what it sent then."""
    svc = HelmService(config(), db, bus := MemoryBus("helm", "lake"))
    await svc.connect()
    await svc.stop()
    return svc, [e.kind for e in bus.published]


async def test_a_refused_event_shows_and_goes_out_after_a_restart() -> None:
    db = Database("memory")
    svc = HelmService(config(), db, Refusing("control.command.succeeded"))
    cmd = await svc.request("ent_PORCH", "light.turn_on", requested_by="cal")
    await svc.outbox.flush()
    assert svc.info()["refused_events"] == 1 and svc.info()["unsent_events"] == 0
    async with httpx.AsyncClient(transport=httpx.ASGITransport(create_app(svc.cfg, svc)), base_url="http://h") as http:
        r = await http.get("/healthz")
        assert r.status_code == 200  # alive: a restart by the container's health check wouldn't help
        assert r.json()["ok"] is False and "1 event" in r.json()["detail"]
        assert (await http.get("/api/info")).json()["refused_events"] == 1

    again, sent = await restarted(db)
    assert sent == ["control.command.succeeded"]
    assert again.info()["refused_events"] == 0 and again.health()["ok"] is True
    assert all(e["sent"] for e in again.outbox.history(cmd.id))


async def test_a_refused_request_goes_out_later_only_while_it_still_waits() -> None:
    """Dispatch pages someone for a request that waits, and its answer may have gone out already."""
    for decided in (False, True):
        db = Database("memory")
        svc = HelmService(config(), db, Refusing("control.command.requested"))
        cmd = await svc.request("ent_DOOR", "lock.unlock", requested_by="cal")
        if decided:
            await svc.reject(cmd.id, "adam", "no")
        await svc.outbox.flush()
        assert svc.info()["refused_events"] == 1
        again, sent = await restarted(db)
        assert sent == ([] if decided else ["control.command.requested"])
        assert again.info()["refused_events"] == 0 and again.health()["ok"] is True
        assert (again.outbox.history(cmd.id)[0]["error"] or "").startswith("dropped: ") == decided


async def test_a_refused_request_whose_time_ran_out_while_helm_was_down_isnt_sent() -> None:
    db = Database("memory")
    svc = HelmService(config(), db, Refusing("control.command.requested"))
    cmd = await svc.request("ent_DOOR", "lock.unlock", requested_by="cal")
    await svc.outbox.flush()
    cmd.expires = now() - timedelta(minutes=1)
    svc._save(cmd)  # nothing has marked it expired yet
    _, sent = await restarted(db)
    assert sent == []


async def test_an_event_sent_late_says_when_it_happened() -> None:
    db = Database("memory")
    box = Outbox(db, bus := MemoryBus("helm", "lake"), "control")
    with db.transaction():
        box.record("setup.changed", "setup:hewie", SETUP)
    db.execute("UPDATE helm_events SET at = ?", ("2026-09-01T08:00:00+00:00",))
    await box.flush()
    assert bus.published[0].time == datetime(2026, 9, 1, 8, tzinfo=UTC)


async def test_an_event_that_is_wrong_in_itself_stays_counted() -> None:
    db = Database("memory")
    box = Outbox(db, Refusing("control.setup.changed"), "control")
    with db.transaction():
        box.record("setup.changed", "setup:hewie", SETUP)
    for _ in range(2):
        await box.flush()
        assert box.refused() == 1
        assert box.retry() == 1
