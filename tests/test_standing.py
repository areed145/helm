"""How a waiting command stands, for whoever has to decide on it (#73)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastapi.testclient import TestClient

from helm.app import create_app
from helm.bus import MemoryBus
from helm.db import Database
from helm.service import CommandError, HelmService

from .conftest import calls, config

HEAT: dict[str, Any] = {
    "name": "heat", "match": {"action": "climate.*"}, "approvals": 2, "approvers": ["owners"], "max_per_hour": 6,
    "limits": {"temperature": {"min": 15, "max": 26}, "mode": {"allowed": ["heat", "cool"]}, "note": {}, "fan": {"min": 1}},
    "interlocks": [{"type": "window", "start": "00:00", "end": "23:59:59.999999"}, {"type": "site_reachable", "site": "lake"}],
}  # fmt: skip


def helm(**kw: Any) -> HelmService:
    return HelmService(config(policies=[HEAT | kw]), Database("memory"), MemoryBus("helm", "lake"))


async def ask(svc: HelmService, by: str = "adam") -> str:
    values = {"temperature": 20, "mode": "heat", "note": "chilly"}
    return (await svc.request("ent_HALL", "climate.set_temperature", values, requested_by=by)).id


async def test_a_waiting_command_says_what_it_is_checked_for() -> None:
    svc = helm()
    stands = await svc.standing(await ask(svc))
    assert stands == {"checks": {"policy": "heat", "stops": [], "looks_at": [
        "temperature is 15 to 26", "mode is one of heat, cool", "at most 6 an hour", "it is between 00:00 and 23:59",
        "lake can be reached"]}}  # fmt: skip


async def test_what_would_stop_it_now_is_said_and_changes_nothing() -> None:
    svc = helm()
    cid = await ask(svc)
    svc.policies.policies[0].limits["temperature"].max = 18  # as when its site's setup changed while it waited
    before = svc.audit.entries(cid)
    assert (await svc.standing(cid))["checks"]["stops"] == ["temperature=20 is above the limit 18"]
    await svc.hold("bea", command_id=cid, reason="wait")  # it has the hold in holds
    assert len((await svc.standing(cid))["checks"]["stops"]) == 1
    assert svc.get(cid).state == "pending" and calls(svc) == [] and svc.audit.entries(cid)[: len(before)] == before


async def test_it_says_who_could_not_approve_or_reject_in_the_words_of_the_refusal() -> None:
    svc = helm()
    cid = await ask(svc)

    async def refused(verb: str, by: str) -> str | None:
        try:
            await (svc.approve(cid, by) if verb == "approve" else svc.reject(cid, by, "no"))
        except CommandError as e:
            return str(e)
        return None

    for by in ("adam", "cal", "agent:seer"):
        said = (await svc.standing(cid, by))["refuses"]
        assert said["approve"] == await refused("approve", by)
        assert said["reject"] in str(await refused("reject", by))
    assert (await svc.standing(cid, "bea"))["refuses"] == {}
    await svc.approve(cid, "bea")
    assert (await svc.standing(cid, "bea"))["refuses"] == {"approve": "bea already approved this command"}  # can still say no
    await svc.reject(cid, "bea", "no")
    assert await svc.standing(cid, "bea") == {}


@pytest.mark.parametrize("words", [True, False])
async def test_an_interlock_of_someone_elses_says_what_it_looks_at_or_its_type(words: bool, monkeypatch: Any) -> None:
    class Quiet:
        async def check(self, cmd: Any, at: Any) -> str | None:
            return None

    if words:
        monkeypatch.setattr(Quiet, "says", lambda self: "nobody is asleep", raising=False)
    monkeypatch.setattr("helm.policy.load", lambda group, kind: Quiet)
    svc = helm(interlocks=[{"type": "quiet_hours"}], max_per_hour=None, limits={"temperature": {}, "mode": {}, "note": {}})
    looks_at = (await svc.standing(await ask(svc)))["checks"]["looks_at"]
    assert looks_at == ["nobody is asleep" if words else "quiet hours"]


async def test_roles_count_where_the_command_was_asked_for_as_they_do_when_approving(monkeypatch: Any) -> None:
    svc = HelmService(config(policies=[HEAT | {"interlocks": []}], roles={"bea": ["owners@lake"], "dan": ["owners@farm"]}),
                      Database("memory"), MemoryBus("helm", "lake"))
    at: list[str | None] = ["lake"]

    async def where(target: str) -> str | None:
        return at[0]

    monkeypatch.setattr(svc, "_where", where)
    cid = await ask(svc)
    for now_at in (None, "farm"):  # Lattice can't say, or it has moved
        at[0] = now_at
        assert (await svc.standing(cid, "bea"))["refuses"] == {}
        assert "at lake" in (await svc.standing(cid, "dan"))["refuses"]["reject"]
    await svc.reject(cid, "bea", "no")


async def test_a_check_that_breaks_or_hangs_still_lets_a_person_read_the_command(monkeypatch: Any) -> None:
    how: list[str] = []

    class Sensor:
        async def check(self, cmd: Any, at: Any) -> str | None:
            if how == ["TimeoutError"]:
                await asyncio.sleep(60)
            if how:
                raise RuntimeError("sensor away")
            return None

    monkeypatch.setattr("helm.policy.load", lambda group, kind: Sensor)
    monkeypatch.setattr("helm.service.CHECKED_IN", 0.05)
    svc = helm(interlocks=[{"type": "sensor"}])
    cid = await ask(svc)
    for why in ("RuntimeError", "TimeoutError"):
        how[:] = [why]
        stands = await svc.standing(cid, "bea")
        assert stands["checks"] == {"policy": "heat", "looks_at": [], "stops": [f"Helm couldn't check it now ({why})"]}
        assert stands["refuses"] == {}


async def test_one_whose_time_ran_out_says_so_before_it_is_swept() -> None:
    svc = helm(expires="0s")
    assert "its approval window closed" in (await svc.standing(await ask(svc)))["checks"]["stops"]


def test_the_api_answers_for_whoever_asks() -> None:
    svc = helm()
    with TestClient(create_app(svc.cfg, svc)) as c:
        body = {"target": "ent_HALL", "action": "climate.set_temperature", "params": {"temperature": 20}, "requested_by": "adam"}
        path = f"/commands/{c.post('/commands', json=body).json()['id']}"
        got = c.get(path).json()
        assert got["checks"]["policy"] == "heat" and got["audit"] and "refuses" not in got
        assert c.get(path, params={"by": "bea"}).json()["refuses"] == {}
        assert "own command" in c.get(path, params={"by": "adam"}).json()["refuses"]["approve"]
