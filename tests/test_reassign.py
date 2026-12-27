"""Moving a waiting command to someone else, as a handover does (relay#50)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from helm.app import create_app
from helm.db import loads
from helm.models import Command, CommandState
from helm.service import CommandError, HelmService


async def ask(svc: HelmService, by: str = "cal") -> Command:
    return await svc.request("ent_DOOR", "lock.unlock", requested_by=by)


async def test_the_next_owner_follows_it_and_the_audit_chain_holds(svc: HelmService) -> None:
    cmd = await ask(svc)
    assert cmd.owner == "cal" and [c.id for c in svc.commands(owner="cal")] == [cmd.id]
    moved = await svc.reassign(cmd.id, "dee", "service:dispatch", owner="cal", handover_id="handover_1")
    assert moved.owner == "dee" and moved.requested_by == "cal" and moved.state is CommandState.PENDING
    assert svc.commands(owner="cal") == [] and [c.id for c in svc.commands(owner="dee")] == [cmd.id]
    last = svc.audit.entries(cmd.id)[-1]
    assert last["event"] == "reassigned" and last["actor"] == "service:dispatch"
    assert last["detail"] == {"from": "cal", "to": "dee", "handover_id": "handover_1"}
    assert svc.audit.verify()["ok"]
    with pytest.raises(CommandError, match="only its owner, dee"):
        await svc.cancel(cmd.id, "cal")
    assert (await svc.cancel(cmd.id, "dee")).state is CommandState.CANCELLED
    with pytest.raises(CommandError, match="is cancelled"):
        await svc.reassign(cmd.id, "cal", "dee")


async def test_nobody_who_has_had_it_can_approve_it(svc: HelmService) -> None:
    cmd = await ask(svc, "adam")
    await svc.reassign(cmd.id, " bea ", "adam")
    await svc.reassign(cmd.id, "cal", "bea")
    with pytest.raises(CommandError, match="requester"):
        await svc.approve(cmd.id, "adam")
    with pytest.raises(CommandError, match="handed to them"):
        await svc.approve(cmd.id, "bea")
    other = await ask(svc)
    await svc.approve(other.id, "adam")
    with pytest.raises(CommandError, match="approved this command"):
        await svc.reassign(other.id, "adam", "cal")
    assert (await svc.approve(other.id, "bea")).state is CommandState.SUCCEEDED


async def test_who_may_reassign(svc: HelmService) -> None:
    cmd = await ask(svc)
    for by, to, why in (("adam", "bea", "only its owner"), ("agent:seer", "bea", "can't reassign"), ("", "bea", "can't reassign"),
                        ("cal", "agent:seer", "to a person"), ("cal", "cal", "already"), ("cal", " ", "to a person")):
        with pytest.raises(CommandError, match=why):
            await svc.reassign(cmd.id, to, by)
    with pytest.raises(CommandError, match="is cal's, not bea's"):
        await svc.reassign(cmd.id, "dee", "service:dispatch", owner="bea")


async def test_capitals_and_spaces_dont_make_two_people_of_one(svc: HelmService) -> None:
    cmd = await ask(svc)
    with pytest.raises(CommandError, match="requester"):
        await svc.approve(cmd.id, "Cal", roles=["owners"])
    with pytest.raises(CommandError, match="already"):
        await svc.reassign(cmd.id, " CAL", "cal")
    await svc.approve(cmd.id, "adam")
    with pytest.raises(CommandError, match="already approved"):
        await svc.approve(cmd.id, "Adam", roles=["owners"])
    with pytest.raises(CommandError, match="approved this command"):
        await svc.reassign(cmd.id, "ADAM", "Cal")
    await svc.reassign(cmd.id, "dee", "Cal")
    assert [c.id for c in svc.commands(owner="Dee")] == [cmd.id]


async def test_the_same_handover_twice_moves_it_once(svc: HelmService) -> None:
    cmd = await ask(svc)
    for _ in range(2):
        await svc.reassign(cmd.id, "dee", "service:dispatch", owner="cal", handover_id="handover_1")
    assert [e["event"] for e in svc.audit.entries(cmd.id)].count("reassigned") == 1


async def test_a_command_from_before_owners_is_its_requesters(svc: HelmService) -> None:
    cmd = await ask(svc)
    body = loads(svc.db.query("SELECT body FROM helm_commands")[0]["body"])
    for k in ("owner", "owner_id", "owners"):
        body.pop(k)
    assert Command.model_validate(body).owner == "cal" == cmd.owner


def test_http(svc: HelmService) -> None:
    c = TestClient(create_app(svc.cfg, svc, start=False))
    cid = c.post("/commands", json={"target": "ent_DOOR", "action": "lock.unlock", "requested_by": "cal"}).json()["id"]
    r = c.post(f"/commands/{cid}/reassign", json={"by": "service:dispatch", "to": "dee", "from": "cal", "handover_id": "h"})
    assert r.status_code == 200 and r.json()["owner"] == "dee"
    assert [x["id"] for x in c.get("/commands", params={"state": "pending", "owner": "dee"}).json()] == [cid]
    assert c.post(f"/commands/{cid}/reassign", json={"by": "cal", "to": "bea"}).status_code == 409
    assert c.post("/commands/nope/reassign", json={"by": "cal", "to": "bea"}).status_code == 404
