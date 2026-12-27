"""Holds for work on equipment: they cover its parts, and are lifted by whoever placed them (relay#345)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from helm.app import create_app
from helm.bus import MemoryBus
from helm.db import Database
from helm.models import Command, CommandState
from helm.reach import MOST_PATHS, LatticeConfig, LatticeSites
from helm.service import CommandError, HelmService

from .conftest import calls, config

ABOVE = {"ent_VALVE": ["ent_COMPRESSOR", "ent_PAD"], "ent_COMPRESSOR": ["ent_PAD"], "ent_FAN": ["ent_PAD"], "ent_PAD": []}
Handler = Callable[[httpx.Request], httpx.Response]


def lattice(req: httpx.Request) -> httpx.Response:
    asked = req.url.path.removeprefix("/api/ns/field/entities/").removesuffix("/path")
    known = {"ent_OLD": "ent_COMPRESSOR"}.get(asked, asked)  # ent_OLD was merged into the compressor
    if known not in ABOVE:
        return httpx.Response(404, json={"error": "unknown entity"})
    return httpx.Response(200, json={"id": known, "paths": [[{"id": i} for i in [*reversed(ABOVE[known]), known]]]})


def down(req: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=req)


def service(handler: Handler = lattice, target: str = "*") -> HelmService:
    finder = LatticeSites(LatticeConfig(url="http://lattice", namespace="field"), httpx.MockTransport(handler))
    policy = {"name": "all", "match": {"target": target}, "approvals": 0, "approvers": ["owners"]}
    return HelmService(config(policies=[policy]), Database("memory"), MemoryBus("helm", "lake"), finder=finder)


async def ask(svc: HelmService, target: str) -> Command:
    return await svc.request(target, "valve.open", requested_by="agent:seer")


async def test_it_covers_the_parts_of_the_equipment_and_nothing_beside_it() -> None:
    svc = service()
    plain = await svc.hold("cal", target="ent_COMPRESSOR")
    assert (await ask(svc, "ent_VALVE")).state is CommandState.SUCCEEDED  # a hold on an entity is on that one only
    await svc.lift(plain.id, "adam", "done")
    await svc.hold("cal", target="ent_COMPRESSOR", for_work=True, reason="new seals")
    said = "ent_COMPRESSOR is on hold by cal for work on it: new seals"
    valve = await ask(svc, "ent_VALVE")
    assert (valve.state, valve.reasons) == (CommandState.BLOCKED, [f"{said} (ent_VALVE is part of it)"])
    assert (await ask(svc, "ent_COMPRESSOR")).reasons == [said]
    for other in ("ent_FAN", "ent_PAD"):
        assert (await ask(svc, other)).state is CommandState.SUCCEEDED
    assert [c["target"] for c in calls(svc)] == ["ent_VALVE", "ent_FAN", "ent_PAD"]


async def test_it_follows_the_equipment_through_a_merge() -> None:
    svc = service()
    await svc.hold("cal", target="ent_OLD", for_work=True)
    assert "ent_VALVE is part of it" in (await ask(svc, "ent_VALVE")).reasons[0]
    assert (await ask(svc, "ent_FAN")).state is CommandState.SUCCEEDED


async def test_not_knowing_counts_as_held(svc: HelmService) -> None:
    def crowded(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"paths": [[{"id": f"ent_{n}"}, {"id": "ent_FAN"}] for n in range(MOST_PATHS)]})

    for one in (service(down), service(crowded), svc):  # the last has no Lattice to ask
        await one.hold("cal", target="ent_COMPRESSOR", for_work=True)  # stopping works without Lattice
        c = await one.request("ent_FAN", "light.turn_on", requested_by="cat")
        assert c.state is CommandState.BLOCKED and "can't tell whether ent_FAN is part of it" in c.reasons[0]
        assert calls(one) == []


async def test_a_target_or_equipment_that_lattice_lost_counts_as_held() -> None:
    svc = service()
    await svc.hold("cal", target="ent_COMPRESSOR", for_work=True)
    assert "can't tell" in (await ask(svc, "ent_STRAY")).reasons[0]
    gone = {k: v for k, v in ABOVE.items() if k != "ent_COMPRESSOR"}

    def retired(req: httpx.Request) -> httpx.Response:
        return lattice(req) if any(f"/{k}/" in req.url.path for k in gone) else httpx.Response(404)

    svc.finder = LatticeSites(LatticeConfig(url="http://lattice", namespace="field"), httpx.MockTransport(retired))
    assert "can't tell" in (await ask(svc, "ent_FAN")).reasons[0]


async def test_it_is_on_equipment_lattice_knows() -> None:
    svc = service()
    with pytest.raises(CommandError, match="Lattice doesn't know ent_COMPRESOR"):
        await svc.hold("cal", target="ent_COMPRESOR", for_work=True)
    with pytest.raises(CommandError, match="give a target"):
        await svc.hold("cal", site="lake", for_work=True)
    assert svc.holds.active() == []


async def test_whoever_placed_it_lifts_it_and_anyone_else_overrides_it() -> None:
    svc = service()
    first = await svc.hold("cal", target="ent_COMPRESSOR", for_work=True)  # cal holds no role
    assert (await svc.hold("cal", target="ent_COMPRESSOR", for_work=True)).id == first.id
    assert (await svc.hold("cal", target="ent_COMPRESSOR")).id != first.id  # a plain one is another
    with pytest.raises(CommandError, match="cal is working on ent_COMPRESSOR, so it is theirs to lift"):
        await svc.lift(first.id, "adam", "we need it")
    assert not (await svc.lift(first.id, "cal", "clear")).overridden

    second = await svc.hold("cal", target="ent_COMPRESSOR", for_work=True)
    with pytest.raises(CommandError, match="needs one of the roles"):
        await svc.lift(second.id, "dot", "we need it", override=True)
    with pytest.raises(CommandError, match="only a person"):
        await svc.lift(second.id, "agent:seer", "we need it", override=True)
    out = await svc.lift(second.id, "adam", "cal went home, and I walked it down", override=True)
    assert out.overridden and out.lifted_by == "adam"

    await svc.outbox.flush()
    assert isinstance(svc.bus, MemoryBus)
    last = svc.bus.published[-1]
    assert last.kind == "control.hold.overridden" and last.entities == ["ent_COMPRESSOR"]
    assert (last.data["placed_by"], last.data["by"]) == ("cal", "adam")
    assert [r["event"] for r in svc.audit.entries(first.id)] == ["hold_placed", "hold_lifted"]
    assert [r["event"] for r in svc.audit.entries(second.id)] == ["hold_placed", "hold_overridden"]


async def test_overriding_takes_a_role_when_only_a_part_has_a_policy() -> None:
    svc = service(target="ent_VALVE")
    hold = await svc.hold("cal", target="ent_COMPRESSOR", for_work=True)
    with pytest.raises(CommandError, match="needs one of the roles"):
        await svc.lift(hold.id, "dot", "we need it", override=True)
    assert (await svc.lift(hold.id, "adam", "cal is clear", override=True)).overridden


async def test_one_placed_while_a_command_is_checked_stops_it(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = service()
    checks = svc.policies.checks

    async def slow(*a: Any) -> list[str]:
        out = await checks(*a)
        await svc.hold("cal", target="ent_COMPRESSOR", for_work=True)
        return out

    monkeypatch.setattr(svc.policies, "checks", slow)
    assert (await ask(svc, "ent_VALVE")).state is CommandState.BLOCKED and calls(svc) == []


def test_over_http() -> None:
    svc = service()
    with TestClient(create_app(config(), svc)) as c:
        assert c.post("/holds", json={"site": "lake", "for_work": True, "by": "cal"}).status_code == 422
        r = c.post("/holds", json={"target": "ent_COMPRESSOR", "for_work": True, "by": "cal"})
        assert r.status_code == 201 and r.json()["for_work"]
        lift = f"/holds/{r.json()['id']}/lift"
        assert c.post(lift, json={"by": "adam", "reason": "x"}).status_code == 409
        assert c.post(lift, json={"by": "adam", "reason": "x", "override": True}).json()["overridden"]
