"""Holds: any person stops a command, an entity or a site; only an approver lets it go on, with a reason (relay#69)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from helm.app import create_app
from helm.bus import MemoryBus
from helm.cli import main
from helm.config import LatticeConfig
from helm.db import Database, now
from helm.holds import Held
from helm.models import Command, CommandState
from helm.reach import LatticeSites
from helm.service import CommandError, HelmService

from .conftest import calls, config
from .test_reach import lattice, service

OWNERS = ["owners"]


async def test_a_held_command_waits_until_an_approver_lifts_it(svc: HelmService) -> None:
    c = await svc.request("ent_DOOR", "lock.unlock", requested_by="cat")
    await svc.approve(c.id, "adam")
    hold = await svc.hold("cal", command_id=c.id, reason="who is that?")  # cal holds no role
    with pytest.raises(CommandError, match="on hold by cal: who is that"):
        await svc.approve(c.id, "bea")
    assert svc.get(c.id).state is CommandState.PENDING and calls(svc) == []
    for by, why in (("cal", "approving needs one of the roles"), ("cat", "the requester")):
        with pytest.raises(CommandError, match=why):
            await svc.lift(hold.id, by, "fine")
    with pytest.raises(CommandError, match="say why"):
        await svc.lift(hold.id, "bea", " ")
    lifted = await svc.lift(hold.id, "bea", "It is the plumber")
    assert (lifted.lifted_by, lifted.lift_reason) == ("bea", "It is the plumber") and calls(svc) == []  # lifting runs nothing
    with pytest.raises(CommandError, match="bea lifted this hold already"):
        await svc.lift(hold.id, "adam", "again")
    assert (await svc.approve(c.id, "bea")).state is CommandState.SUCCEEDED
    trail = [(r["event"], r["actor"]) for r in svc.audit.entries(c.id)]
    assert trail[2:5] == [("hold_placed", "cal"), ("hold_lifted", "bea"), ("approved", "bea")] and svc.audit.verify()["ok"]
    await svc.outbox.flush()
    assert isinstance(svc.bus, MemoryBus)
    sent = [e for e in svc.bus.published if e.kind.startswith("control.hold.")]
    assert [e.kind for e in sent] == ["control.hold.placed", "control.hold.lifted"]
    assert all(e.correlation == c.correlation and e.entities == ["ent_DOOR"] for e in sent)


@pytest.mark.parametrize("by", ["agent:seer", "service:dispatch", " "])
async def test_only_a_person_holds_or_lifts(svc: HelmService, by: str) -> None:
    hold = await svc.hold("cal", target="ent_PORCH")
    with pytest.raises(CommandError, match="person"):
        await svc.hold(by, target="ent_DOOR")
    with pytest.raises(CommandError, match="person"):
        await svc.lift(hold.id, by, "fine", roles=OWNERS)


async def test_a_hold_on_an_entity_stops_commands_that_would_run_at_once(svc: HelmService) -> None:
    hold = await svc.hold("cal", target="ent_PORCH", reason="someone is on the ladder")
    c = await svc.request("ent_PORCH", "light.turn_on", requested_by="agent:seer")
    assert (c.state, c.reasons) == (CommandState.BLOCKED, ["ent_PORCH is on hold by cal: someone is on the ladder"])
    assert not (await svc.preview("ent_PORCH", "light.turn_on"))["allowed"]
    assert (await svc.request("ent_HALL", "light.turn_on", requested_by="agent:seer")).state is CommandState.SUCCEEDED
    with pytest.raises(CommandError, match="needs one of the roles"):
        await svc.lift(hold.id, "cal", "down now")
    await svc.lift(hold.id, "adam", "down now")
    assert len(calls(svc)) == 1  # what was blocked doesn't come back
    assert (await svc.request("ent_PORCH", "light.turn_on", requested_by="agent:seer")).state is CommandState.SUCCEEDED


async def test_a_hold_on_a_site_stops_what_is_there_and_what_cannot_be_placed() -> None:
    svc = service()  # ent_PUMP is at hewie, ent_PORCH at lake, ent_LOST nowhere
    with pytest.raises(CommandError, match="no site 'hewey'"):
        await svc.hold("cal", site="hewey")
    await svc.hold("cal", site="lake")
    assert (await svc.request("ent_PUMP", "switch.turn_on", requested_by="agent:seer")).state is CommandState.SUCCEEDED
    c = await svc.request("ent_PORCH", "switch.turn_on", requested_by="agent:seer")
    assert (c.state, c.reasons) == (CommandState.BLOCKED, ["everything at lake is on hold by cal"])
    lost = await svc.request("ent_LOST", "switch.turn_on", requested_by="cat")
    assert "can't tell which site ent_LOST is at" in lost.reasons[0]


async def test_a_site_hold_stops_everything_when_lattice_is_down_or_not_set_up(svc: HelmService) -> None:
    def down(req: httpx.Request) -> httpx.Response:
        if "PUMP" in req.url.path:
            raise httpx.ConnectError("refused", request=req)
        return lattice(req)

    for one in (service(handler=down, site="lake"), svc):
        await one.hold("cal", site="lake")
        action = "light.turn_on" if one is svc else "switch.turn_on"
        assert (await one.request("ent_PUMP", action, requested_by="cat")).state is CommandState.BLOCKED
        assert calls(one) == []


@pytest.mark.parametrize("scope", ["command_id", "target", "site"])
async def test_a_hold_called_while_a_command_is_checked_still_stops_it(monkeypatch: pytest.MonkeyPatch, scope: str) -> None:
    svc = HelmService(config(), Database("memory"), MemoryBus("helm", "lake"))
    c = await svc.request("ent_DOOR", "lock.unlock", requested_by="cat")
    await svc.approve(c.id, "adam")
    checks = svc.policies.checks

    async def slow(policy: Any, cmd: Command, at: Any, limited: bool) -> list[str]:
        out = await checks(policy, cmd, at, limited)
        await svc.hold("cal", **{scope: {"command_id": c.id, "target": "ent_DOOR", "site": "lake"}[scope]})
        return out

    monkeypatch.setattr(svc.policies, "checks", slow)
    out = await svc.approve(c.id, "bea")
    assert out.state is CommandState.BLOCKED and "on hold by cal" in out.reasons[0] and calls(svc) == []


async def test_a_held_command_can_still_end_and_its_hold_ends_with_it(svc: HelmService) -> None:
    a, b, x = [await svc.request("ent_DOOR", "lock.unlock", requested_by="cat") for _ in range(3)]
    first = await svc.hold("cal", command_id=a.id)
    assert await svc.hold("cal", command_id=a.id) == first  # one tap or two, one hold
    for c in (b, x):
        await svc.hold("cal", command_id=c.id)
    assert len(svc.holds.active()) == 3
    await svc.reject(a.id, "adam", "no")
    await svc.cancel(b.id, "cat")
    assert svc.expire(now().replace(year=now().year + 1)) == [x.id]
    assert svc.holds.active() == [] and len(svc.holds.all(10)) == 3
    for refused in (svc.hold("cal", command_id=a.id), svc.lift(first.id, "adam", "late")):
        with pytest.raises(CommandError, match="is rejected"):
            await refused


async def test_two_who_lift_at_once_lift_it_once(svc: HelmService) -> None:
    hold = await svc.hold("cal", target="ent_DOOR")
    got = await asyncio.gather(*(svc.lift(hold.id, by, "fine") for by in ("adam", "bea")), return_exceptions=True)
    assert [isinstance(g, CommandError) for g in got] == [False, True]


def test_holds_over_http() -> None:
    cfg = config(http={"token": "t", "callers": [{"name": "agent:seer", "token": "s"}]})
    shared, seer = {"Authorization": "Bearer t"}, {"Authorization": "Bearer s"}
    with TestClient(create_app(cfg, HelmService(cfg, Database("memory"), MemoryBus("helm", "lake")))) as c:
        cid = c.post("/commands", headers=seer, json={"target": "ent_DOOR", "action": "lock.unlock"}).json()["id"]
        assert c.post("/holds", headers=seer, json={"command_id": cid}).status_code == 403
        assert c.post("/holds", headers=shared, json={"by": "cal"}).status_code == 422
        assert c.post("/holds", headers=shared, json={"by": "cal", "command_id": cid, "site": "lake"}).status_code == 422
        assert c.post("/holds", headers=shared, json={"by": "cal", "command_id": "nope"}).status_code == 404
        r = c.post("/holds", headers=shared, json={"by": "cal", "command_id": cid, "reason": "wait"})
        assert r.status_code == 201
        hold = r.json()
        assert c.get(f"/commands/{cid}", headers=shared).json()["holds"] == [hold]
        [listed] = c.get("/commands", headers=shared, params={"state": "pending"}).json()
        assert listed["holds"] == [hold]
        assert c.get("/holds", headers=seer).json() == [hold | {"exercise": False}]
        assert c.get("/api/info", headers=shared).json()["holds"] == 1
        lift = f"/holds/{hold['id']}/lift"
        assert c.post(lift, headers=shared, json={"by": "adam"}).status_code == 422
        assert c.post(lift, headers=shared, json={"by": "cal", "reason": "fine"}).status_code == 409
        assert c.post(lift, headers=shared, json={"by": "adam", "reason": "fine"}).json()["lifted_by"] == "adam"
        assert c.get("/holds", headers=shared).json() == []
        assert [h["id"] for h in c.get("/holds", headers=shared, params={"active": False}).json()] == [hold["id"]]


async def test_each_persons_hold_is_their_own() -> None:
    svc = service()
    first = await svc.hold("cal", target=" ent_PORCH ")  # as pasted: it still stops the porch
    assert first.target == "ent_PORCH" and (await svc.hold("cal", target="ent_PORCH", reason="more")).id == first.id
    second = await svc.hold("bea", target="ent_PORCH", reason="someone is inside")
    assert second.id != first.id
    await svc.lift(first.id, "adam", "cal is done")
    c = await svc.request("ent_PORCH", "light.turn_on", requested_by="agent:seer")
    assert (c.state, c.reasons) == (CommandState.BLOCKED, ["ent_PORCH is on hold by bea: someone is inside"])


async def test_an_approval_that_meets_a_new_hold_is_not_recorded(svc: HelmService, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hold lands between an approval's first look and the moment it is recorded."""
    c = await svc.request("ent_DOOR", "lock.unlock", requested_by="cat")
    assert c.state is CommandState.PENDING
    look = svc.held

    async def late(cmd: Command) -> Held:
        seen = await look(cmd)
        await svc.hold("cal", target="ent_DOOR")
        return seen

    monkeypatch.setattr(svc, "held", late)
    with pytest.raises(CommandError, match="on hold by cal"):
        await svc.approve(c.id, "bea")
    assert svc.get(c.id).approvals == [] and calls(svc) == []


async def test_a_hold_on_a_thing_follows_it_when_it_is_merged() -> None:
    now_is, down = {"ent_OLD": "ent_NEW"}, False

    def lattice(req: httpx.Request) -> httpx.Response:
        if down:
            raise httpx.ConnectError("no route")
        entity = req.url.path.removeprefix("/api/ns/house/entities/")
        if req.url.path.endswith("/path"):  # there are two hierarchies, and none is asked for
            return httpx.Response(400, json={"error": "say which hierarchy"})
        if entity == "ent_UNKNOWN":
            return httpx.Response(404, json={"error": "unknown entity"})
        return httpx.Response(200, json={"id": now_is.get(entity, entity)})

    finder = LatticeSites(LatticeConfig(url="http://lattice", namespace="house"), httpx.MockTransport(lattice))
    svc = HelmService(config(), Database("memory"), MemoryBus("helm", "lake"), finder=finder)

    async def ask(target: str) -> list[str]:
        return (await svc.request(target, "light.turn_on", requested_by="cal")).reasons

    hold = await svc.hold("bea", target="ent_OLD", reason="sparks")
    assert await ask("ent_NEW") == ["ent_OLD is on hold by bea: sparks (ent_NEW is the same thing now)"]
    assert await ask("ent_OLD") == ["ent_OLD is on hold by bea: sparks"]
    assert await ask("ent_PORCH") == [] and await ask("ent_UNKNOWN") == []
    down = True
    [why] = await ask("ent_PORCH")
    assert why == "ent_OLD is on hold by bea: sparks (and Helm can't tell whether ent_PORCH is the same thing)"
    await svc.lift(hold.id, "adam", "fixed")
    down = False
    await svc.hold("bea", target="ent_NEW")
    assert await ask("ent_OLD") == ["ent_NEW is on hold by bea (ent_OLD is the same thing now)"]
    now_is.clear()  # the merge was undone
    assert await ask("ent_OLD") == []


class Merged:
    """A pretend Lattice where ``ent_OLD`` was merged into ``ent_NEW``."""

    down = False

    async def current(self, entity: str) -> str:
        if self.down:
            raise OSError("no route")
        return "ent_NEW" if entity == "ent_OLD" else entity

    async def above(self, target: str) -> set[str]:
        return {await self.current(target)}

    async def site_of(self, target: str, sites: list[str]) -> str | None:
        return "lake"


async def test_a_hold_by_the_old_id_called_during_the_checks_stops_the_command(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = HelmService(config(), Database("memory"), MemoryBus("helm", "lake"), finder=Merged())
    checks = svc.policies.checks

    async def slow(policy: Any, cmd: Command, at: Any, limited: bool) -> list[str]:
        out = await checks(policy, cmd, at, limited)
        if not svc.holds.active() and svc.commands():  # only once it is about to run
            await svc.hold("cal", target="ent_OLD")
        return out

    monkeypatch.setattr(svc.policies, "checks", slow)
    c = await svc.request("ent_NEW", "light.turn_on", requested_by="cal")
    assert c.state is CommandState.BLOCKED and c.reasons == ["ent_OLD is on hold by cal"] and calls(svc) == []


@pytest.mark.parametrize("down", [False, True])
@pytest.mark.parametrize(("held", "ruled"), [("ent_OLD", "ent_NEW"), ("ent_NEW", "ent_OLD"), ("ent_OLD", "ent_N*")])
async def test_lifting_a_hold_after_a_merge_takes_the_role_for_either_id(held: str, ruled: str, down: bool) -> None:
    valve = {"name": "valve", "match": {"target": ruled}, "approvals": 1, "approvers": ["owners"]}
    finder = Merged()
    svc = HelmService(config(policies=[valve]), Database("memory"), MemoryBus("helm", "lake"), finder=finder)
    hold = await svc.hold("bea", target=held)
    finder.down = down
    with pytest.raises(CommandError, match="needs one of the roles"):
        await svc.lift(hold.id, "cal", "looks fine")
    assert (await svc.lift(hold.id, "adam", "looks fine")).lifted_by == "adam"


async def test_everything_is_held_after_a_backup_was_put_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], svc: HelmService
) -> None:
    """Helm may not know what ran since (relay#744), so nothing runs before a person has looked, also without approval."""
    hold = svc.hold_all("adam", "Put back from the backup of 02:30")
    assert svc.hold_all("adam", "again").id == hold.id
    c = await svc.request("ent_LAMP", "light.turn_on", requested_by="service:dispatch", key="task_1")
    assert c.state is CommandState.BLOCKED and "Put back from the backup" in c.reasons[0] and calls(svc) == []
    with pytest.raises(CommandError, match="needs one of the roles"):
        await svc.lift(hold.id, "cal", "fine")
    await svc.lift(hold.id, "adam", "The list was gone through")
    assert calls(svc) == []
    assert (await svc.request("ent_LAMP", "light.turn_on", requested_by="cat")).state is CommandState.SUCCEEDED

    conf = tmp_path / "h.yaml"
    conf.write_text(json.dumps({"site": "lake", "store": f"sqlite:///{tmp_path}/h.db", "relay": {"enabled": False}}))
    await asyncio.to_thread(main, ["-c", str(conf), "hold-all", "--by", "adam", "--reason", "Put back"])
    said = json.loads(capsys.readouterr().out)
    assert said["hold"].startswith("hold_") and said["waiting"] == []
    with pytest.raises(SystemExit, match="person"):
        await asyncio.to_thread(main, ["-c", str(conf), "hold-all", "--by", "agent:seer", "--reason", "Put back"])


async def test_a_hold_on_everything_covers_a_site_that_is_heard_of_later() -> None:
    later = service(site="lake")
    later.hold_all("adam", "Put back from a backup")
    for target in ("ent_PUMP", "ent_LOST"):
        got = await later.request(target, "light.turn_on", requested_by="cat")
        assert got.state is CommandState.BLOCKED and got.reasons == ["everything is on hold by adam: Put back from a backup"]


async def test_a_hold_on_everything_is_lifted_by_who_placed_it_or_an_approver_everywhere(svc: HelmService) -> None:
    hold = svc.hold_all("dee", "Put back from a backup")
    with pytest.raises(CommandError, match="at every site"):
        await svc.lift(hold.id, "eve", "fine", roles=["owners@lake"])
    assert (await svc.lift(hold.id, "dee", "fine", roles=["owners@lake"])).lifted_by == "dee"
    hold = svc.hold_all("dee", "Put back again")
    assert (await svc.lift(hold.id, "eve", "fine", roles=OWNERS)).lifted_by == "eve"
