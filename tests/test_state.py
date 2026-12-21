"""The state interlock: commands that wait on what Relay last reported about the equipment."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from relay import Envelope, Source

from helm.app import create_app
from helm.bus import MemoryBus
from helm.config import Config, load_config
from helm.db import Database, now
from helm.models import CommandState
from helm.service import HelmService
from helm.state import StateStore, read_event

from .conftest import calls, config

EXAMPLES = Path(__file__).parent.parent / "examples"

POLICIES: list[dict[str, Any]] = [
    {"name": "lock", "match": {"action": "lock.lock"},
     "interlocks": [{"type": "state", "entity": "binary_sensor.front_door", "is": "off", "why": "the front door is open"}]},
    {"name": "pump", "match": {"action": "switch.turn_on", "target": "lt-pump*"},
     "interlocks": [{"type": "state", "attribute": "level", "above": 20, "max_age": "10m"},
                    {"type": "state", "not": ["on"]}]},
]


def ha_event(entity_id: str, state: str | None, *, entities: tuple[str, ...] = (), ago: float = 0,
             **attributes: Any) -> Envelope:
    new = None if state is None else {"entity_id": entity_id, "state": state, "attributes": attributes}
    return Envelope(source=Source(service="home-assistant", site="lake"), kind="ha.state.changed",
                    data={"entity_id": entity_id, "old_state": None, "new_state": new}, entities=list(entities),
                    time=now() - timedelta(seconds=ago))


async def started(cfg: Config) -> tuple[HelmService, MemoryBus]:
    bus = MemoryBus("helm", "lake")
    svc = HelmService(cfg, Database("memory"), bus)
    await svc.connect()
    return svc, bus


async def test_lock_waits_for_the_door() -> None:
    svc, bus = await started(config(policies=POLICIES, state={"subjects": ["ha.lake.state.changed"]}))
    unknown = await svc.request("lt-frontlock", "lock.lock", requested_by="seer")
    assert unknown.state is CommandState.BLOCKED and unknown.reasons == ["the front door is open"]

    await bus.deliver(ha_event("binary_sensor.front_door", "on", entities=("lt-frontdoor",)))
    assert svc.states.get("lt-frontdoor") is not None and svc.states.get("binary_sensor.front_door") is not None
    assert (await svc.request("lt-frontlock", "lock.lock", requested_by="seer")).state is CommandState.BLOCKED

    await bus.deliver(ha_event("binary_sensor.front_door", "off"))
    ok = await svc.request("lt-frontlock", "lock.lock", requested_by="seer")
    assert ok.state is CommandState.SUCCEEDED and len(calls(svc)) == 1

    await bus.deliver(ha_event("binary_sensor.front_door", "on", ago=60))  # older than what is stored: ignored
    s = svc.states.get("binary_sensor.front_door")
    assert s is not None and s.state == "off"
    preview = await svc.preview("lt-frontlock", "lock.lock")
    assert preview["allowed"] is True
    await svc.stop()


async def test_target_attributes_numbers_and_age() -> None:
    svc, bus = await started(config(policies=POLICIES, state={"subjects": ["ha.lake.state.changed"]}))
    await bus.deliver(ha_event("switch.pump", "off", entities=("lt-pump1",), level=12))
    low = await svc.request("lt-pump1", "switch.turn_on", requested_by="seer")
    assert low.reasons == ["lt-pump1's level is 12 and must be above 20"]

    await bus.deliver(ha_event("switch.pump", "off", entities=("lt-pump1",), level=35))
    assert (await svc.request("lt-pump1", "switch.turn_on", requested_by="seer")).state is CommandState.SUCCEEDED

    await bus.deliver(ha_event("switch.pump", "on", entities=("lt-pump1",), level=35))
    on = await svc.request("lt-pump1", "switch.turn_on", requested_by="seer")
    assert on.reasons == ["lt-pump1 is 'on' and must not be on"]

    await bus.deliver(ha_event("switch.pump", "unavailable", entities=("lt-pump1",), level=35))
    gone = await svc.request("lt-pump1", "switch.turn_on", requested_by="seer")
    assert gone.reasons == ["lt-pump1 is 'unavailable' and is not known"]

    svc.states.db.execute("UPDATE helm_state SET at = ?", ((now() - timedelta(hours=1)).isoformat(),))
    stale = await svc.request("lt-pump1", "switch.turn_on", requested_by="seer")
    assert "stale" in stale.reasons[0]

    await bus.deliver(ha_event("switch.pump", None, entities=("lt-pump1",)))  # removed from Home Assistant
    removed = await svc.request("lt-pump1", "switch.turn_on", requested_by="seer")
    assert removed.reasons[0] == "lt-pump1's level is None and is not known"
    await svc.stop()


async def test_checked_again_before_running() -> None:
    cfg = config(policies=[{"name": "unlock", "match": {"action": "lock.unlock"}, "approvals": 1,
                            "interlocks": [{"type": "state", "entity": "alarm", "is": "disarmed"}]}],
                 state={"subjects": ["ha.lake.state.changed"]})
    svc, bus = await started(cfg)
    await bus.deliver(ha_event("alarm_control_panel.house", "disarmed", entities=("alarm",)))
    c = await svc.request("lt-frontlock", "lock.unlock", requested_by="seer")
    assert c.state is CommandState.PENDING
    await bus.deliver(ha_event("alarm_control_panel.house", "armed_away", entities=("alarm",)))
    c = await svc.approve(c.id, "adam")
    assert c.state is CommandState.BLOCKED and "armed_away" in c.reasons[0] and calls(svc) == []
    await svc.stop()


def test_bad_state_interlocks() -> None:
    with pytest.raises(ValueError, match="unknown option"):
        HelmService(config(policies=[{"name": "x", "interlocks": [{"type": "state", "is": "off", "iz": 1}]}]),
                    Database("memory"), MemoryBus())
    with pytest.raises(ValueError, match="at least one"):
        HelmService(config(policies=[{"name": "x", "interlocks": [{"type": "state", "entity": "e"}]}]),
                    Database("memory"), MemoryBus())


def test_read_event_shapes() -> None:
    flat = Envelope(source=Source(service="x", site="lake"), kind="plant.tag.changed",
                    data={"entity_id": "pump-3", "state": 1, "attributes": {"rpm": 1200}}, entities=["lt-pump3"])
    assert read_event(flat) == (["lt-pump3", "pump-3"], "1", {"rpm": 1200})
    other = Envelope(source=Source(service="x", site="lake"), kind="ha.event.fired", data={"event_type": "call_service"})
    assert read_event(other) is None
    assert StateStore(Database("memory")).update(other) == 0


def test_states_route() -> None:
    svc = HelmService(config(), Database("memory"), MemoryBus("helm", "lake"))
    svc.states.update(ha_event("light.office", "on", entities=("lt-officelight",), brightness=128))
    with TestClient(create_app(svc.cfg, svc, start=False)) as http:
        rows = http.get("/api/states").json()
        assert [r["entity"] for r in rows] == ["light.office", "lt-officelight"]
        assert http.get("/api/states", params={"entity": "lt-officelight"}).json()[0]["attributes"] == {"brightness": 128}
        assert http.get("/api/states", params={"entity": "nope"}).status_code == 404
        assert http.get("/api/info").json()["state"]["entities"] == 2


async def test_lake_example(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lake house config loads, and with no state reported yet, refuses the lock and asks approval to unlock."""
    monkeypatch.setenv("LAKE_HA_TOKEN", "t")
    cfg = load_config(EXAMPLES / "helm.lake.yaml", store="memory", relay={"enabled": False})
    svc = HelmService(cfg, Database("memory"), MemoryBus("helm", "lake"))
    office = next(k for k, v in cfg.adapters["lake-ha"]["entities"].items() if v == "light.office")
    front = next(k for k, v in cfg.adapters["lake-ha"]["entities"].items() if v == "lock.front_door")
    light = await svc.preview(office, "light.turn_on", {"brightness_pct": 40})
    assert light["allowed"] and light["would"]["body"] == {"entity_id": "light.office", "brightness_pct": 40}
    assert (await svc.preview(office, "light.turn_on", {"brightness_pct": 140}))["allowed"] is False
    lock = await svc.preview(front, "lock.lock")
    assert lock["allowed"] is False and lock["reasons"] == ["the front door is open, or its state is unknown"]
    unlock = await svc.preview(front, "lock.unlock")
    assert unlock["approvals_needed"] == 1 and unlock["policy"] == "unlock"
    assert (await svc.preview(front, "lock.open"))["reasons"] == ["no policy allows this command"]
