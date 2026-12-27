"""How the last days' commands went (#62)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from helm.app import create_app
from helm.db import iso, now
from helm.mcp_server import build_server
from helm.models import CommandState, ConfirmState
from helm.service import CommandError, HelmService

from .test_confirm import LATER, House


async def test_whether_commands_were_seen_to_work() -> None:
    house = House()
    await house.ask()
    house.say("locked")
    await house.svc.confirm()
    house.say("unlocked")
    jam = await house.ask()
    await house.svc.confirm(now() + LATER)
    await house.ask()  # still being looked for
    unknown = await house.ask()
    unknown.confirmation = None  # as one with nothing to look for
    house.svc._save(unknown)
    assert house.now(jam)[0] is ConfirmState.UNCONFIRMED

    m = house.svc.measures()
    assert (m.site, m.commands, m.states[CommandState.SUCCEEDED]) == ("lake", 4, 4)
    assert (m.seen.confirmed, m.seen.unconfirmed, m.seen.waiting, m.seen.unknown) == (1, 1, 1, 1)
    assert m.approved.count == 0 and m.approved.median_s is None  # nobody had to approve any


async def test_time_to_approval_is_to_the_last_one_needed(svc: HelmService) -> None:
    cmd = await svc.request("ent_DOOR", "lock.lock", {}, requested_by="cal")
    await svc.request("ent_DOOR", "lock.unlock", {}, requested_by="cal")  # nobody approves it
    await svc.request("ent_VALVE", "valve.open", {}, requested_by="cal")  # an interlock blocks it
    await svc.approve(cmd.id, "adam")
    assert svc.measures().approved.count == 0  # it needs two
    done = await svc.approve(cmd.id, "bea")
    done.approvals[0].at, done.approvals[1].at = done.created + timedelta(minutes=1), done.created + timedelta(minutes=9)
    svc._save(done)

    m = svc.measures()
    assert (m.approved.count, m.approved.median_s, m.approved.longest_s) == (1, 540, 540)
    assert {s.value: n for s, n in m.states.items() if n} == {"succeeded": 1, "pending": 1, "blocked": 1}


async def test_only_the_days_asked_for(svc: HelmService) -> None:
    old = await svc.request("ent_LAMP", "light.turn_on", {}, requested_by="cal")
    svc.db.execute("UPDATE helm_commands SET created = ? WHERE id = ?", (iso(now() - timedelta(days=8)), old.id))
    assert (svc.measures(7).commands, svc.measures(9).commands) == (0, 1)
    for days in (0, 91):
        with pytest.raises(CommandError):
            svc.measures(days)


async def test_over_http_and_mcp(svc: HelmService) -> None:
    await svc.request("ent_LAMP", "light.turn_on", {}, requested_by="cal")
    http = TestClient(create_app(svc.cfg, svc, start=False))
    got = http.get("/api/measures", params={"days": 1}).json()
    # Conn reads these names
    assert got["days"] == 1 and got["states"]["succeeded"] == 1 and set(got["states"]) == {s.value for s in CommandState}
    assert set(got["seen"]) == {"confirmed", "unconfirmed", "waiting", "unknown"}
    assert got["approved"] == {"count": 0, "median_s": None, "longest_s": None}
    assert http.get("/api/measures", params={"days": 91}).status_code == 422
    async with Client(build_server(svc)) as mcp:
        assert (await mcp.call_tool("get_measures", {"days": 1})).data["states"] == got["states"]
