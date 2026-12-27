"""The catalog: actions by interface, previewed on whatever has it, and never carried out for now (areed145/relay#81)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from helm.app import create_app
from helm.bus import MemoryBus
from helm.catalog import CatalogError, LatticeThings, Thing
from helm.config import Config
from helm.db import Database
from helm.models import CommandState
from helm.reach import LatticeConfig
from helm.service import HelmService

EXAMPLE = Path(__file__).parent.parent / "examples" / "helm.home.yaml"
VALVE = {"label": "Can be opened in part", "actions": {"set_position": {
    "params": {"percent": {"type": "number", "min": 0, "max": 100, "unit": "%"}, "fast": {"type": "boolean", "required": False}},
    "confirm": {"signal": "position", "param": "percent", "tolerance": 2}, "calls": [{"action": "choke.set"}]}}}


def one(target: str, interface: str, signal: str, by: str | None = None, **attributes: Any) -> Thing:
    return Thing(id=target, name=target.removeprefix("lt-"), interfaces=[interface], attributes=attributes,
                 signals={interface: {signal: [{"id": by or target}]}})


class Things:
    def __init__(self) -> None:
        self.all = {t.id: t for t in [
            one("lt-door", "lockable", "locked", domain="lock"), one("lt-porch", "switchable", "power", domain="light"),
            one("lt-plug", "switchable", "power", domain="switch"), one("lt-siren", "switchable", "power", domain="siren"),
            one("lt-well", "adjustable", "position", by="lt-well-position"), Thing(id="lt-shed", name="Shed")]}

    async def thing(self, target: str) -> Thing:
        if target not in self.all:
            raise CatalogError(f"Lattice doesn't know {target}")
        return self.all[target]


def says(value: Any, **more: Any) -> list[dict[str, Any]]:
    return [{"components": {"state": {"value": value, "quality": "good", "time": "2026-12-27T12:00:00Z"} | more}}]


def node(**over: Any) -> HelmService:
    raw = yaml.safe_load(EXAMPLE.read_text()) | {"store": "memory"}
    raw["lattice"]["token"] = ""
    raw["catalog"]["adjustable"] = VALVE
    bus = MemoryBus("helm", "lake")
    bus.last = {"lt-door": says("unlocked")}
    return HelmService(Config.model_validate(raw | over), Database("memory"), bus, things=Things())


def last(svc: HelmService) -> dict[str, list[dict[str, Any]]]:
    assert isinstance(svc.bus, MemoryBus) and svc.bus.last is not None
    return svc.bus.last


def logged(svc: HelmService) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = svc.adapters["house"].calls  # type: ignore[attr-defined]
    return calls


async def test_a_lock_is_previewed_by_what_it_can_do() -> None:
    svc = node()
    got = await svc.preview("lt-door", "lockable.lock")
    assert got["allowed"] and got["policy"] == "locks" and got["approvals_needed"] == 1
    assert got["call"] == "lock.lock" and got["would"]["would"] == "log lock.lock on lt-door"
    assert (got["expected"]["value"], got["expected"]["entity"], got["expected"]["signal"]) == ("locked", "lt-door", "locked")
    assert logged(svc) == []


@pytest.mark.parametrize(("target", "call"), [("lt-porch", "light.turn_on"), ("lt-plug", "switch.turn_on")])
async def test_the_call_goes_by_what_the_thing_is(target: str, call: str) -> None:
    assert (await node().preview(target, "switchable.turn_on"))["call"] == call


@pytest.mark.parametrize(("target", "action", "why"), [
    ("lt-door", "lockable.open", "lockable has no action 'open': it has lock and unlock"),
    ("lt-door", "lockable", "lockable has no action '': it has lock and unlock"),
    ("lt-porch", "lockable.lock", "porch is not lockable in Lattice, so lockable.lock is not for it: it is switchable"),
    ("lt-shed", "lockable.lock", "Shed is not lockable in Lattice, so lockable.lock is not for it: it has no interface"),
    ("lt-siren", "switchable.turn_on", "the catalog has no call for switchable.turn_on on siren: its domain is siren"),
    ("lt-nobody", "lockable.lock", "Lattice doesn't know lt-nobody"),
])
async def test_an_action_that_is_not_for_it_is_refused_with_why(target: str, action: str, why: str) -> None:
    got = await node().preview(target, action)
    assert not got["allowed"] and got["reasons"] == [why] and got["would"] is None


@pytest.mark.parametrize(("states", "why"), [
    (says("jammed"), "and it is jammed"), ([], "Relay has no one last value of it"),
    (says("unlocked", quality="bad"), "its last value is bad"),
])
async def test_what_must_be_so_first_is_checked_and_not_knowing_is_no(states: list[dict[str, Any]], why: str) -> None:
    svc = node()
    last(svc)["lt-door"] = states
    [reason] = (await svc.preview("lt-door", "lockable.lock"))["reasons"]
    assert reason.startswith("lockable.lock needs locked to be unlocked or locked, and ") and why in reason


async def test_without_relay_what_must_be_so_first_is_not_known() -> None:
    svc = node()
    svc.bus.last = None  # type: ignore[attr-defined]
    assert not (await svc.preview("lt-door", "lockable.lock"))["allowed"]


async def test_no_catalog_action_is_carried_out() -> None:
    svc = node(policies=[{"name": "all", "limits": {"percent": {}}}])  # the widest policy, with no approval
    for target, action, params, why in [
        ("lt-porch", "switchable.turn_on", {}, "can only be previewed for now"),
        ("lt-well", "adjustable.set_position", {"percent": 40}, "can only be previewed for now"),
        ("lt-door", "lockable.open", {}, "lockable has no action 'open'"),
    ]:
        assert (await svc.preview(target, action, params))["allowed"] or action == "lockable.open"
        cmd = await svc.request(target, action, params, requested_by="bea")
        assert cmd.state is CommandState.BLOCKED and len(cmd.reasons) == 1 and why in cmd.reasons[0]
    assert logged(svc) == []
    assert (await svc.request("lt-porch", "light.turn_on", requested_by="bea")).state is CommandState.SUCCEEDED  # as ever


async def test_one_waiting_from_before_the_catalog_is_not_carried_out_either() -> None:
    before = node(catalog={}, policies=[{"name": "all", "approvals": 1}])
    cmd = await before.request("lt-door", "lockable.lock", requested_by="bea")
    assert cmd.state is CommandState.PENDING
    svc = HelmService(node().file, before.db, before.bus, things=Things())
    got = await svc.approve(cmd.id, "adam")
    assert got.state is CommandState.BLOCKED and logged(svc) == []


async def test_a_rule_for_the_call_holds_for_the_catalogs_name_too() -> None:
    """A wide policy after a strict one for ``lock.*`` must not let a lock through by its other name."""
    svc = node(policies=[{"name": "strict", "match": {"action": "lock.*"}, "approvals": 2}, {"name": "wide"}])
    assert (await svc.preview("lt-door", "lockable.unlock"))["policy"] == "strict"
    assert (await svc.preview("lt-porch", "switchable.turn_on"))["policy"] == "wide"


async def test_the_rate_counts_what_ran_by_the_calls_name() -> None:
    svc = node(policies=[{"name": "lights", "match": {"action": "light.*"}, "max_per_hour": 1}])
    await svc.request("lt-porch", "light.turn_on", requested_by="bea")
    assert (await svc.preview("lt-porch", "switchable.turn_on"))["reasons"] == ["more than 1 per hour on lt-porch"]


CHOKES = {"name": "chokes", "match": {"action": "choke.set"}, "limits": {"percent": {"max": 60, "required": True}}}


@pytest.mark.parametrize(("params", "why"), [
    ({"percent": 40}, []), ({}, ["percent is required"]), ({"percent": "40"}, ["percent='40' is not a number"]),
    ({"percent": True}, ["percent=True is not a number"]), ({"percent": 70}, ["percent=70 is above the limit 60"]),
    ({"percent": -1}, ["percent=-1 is below 0, the least it takes"]),
])
async def test_values_are_checked_by_the_catalog_and_the_policy(params: dict[str, Any], why: list[str]) -> None:
    got = await node(policies=[CHOKES]).preview("lt-well", "adjustable.set_position", params)
    assert got["reasons"] == why and got["allowed"] is (not why)


async def test_a_value_the_action_does_not_take_is_refused() -> None:
    got = await node(policies=[CHOKES]).preview("lt-well", "adjustable.set_position", {"percent": 40, "slow": 1})
    assert "it takes no slow, only percent and fast" in got["reasons"]


async def test_the_effect_is_the_value_asked_for_on_the_reading_that_shows_it() -> None:
    got = (await node(policies=[CHOKES]).preview("lt-well", "adjustable.set_position", {"percent": 40}))["expected"]
    assert (got["value"], got["tolerance"], got["entity"]) == (40, 2, "lt-well-position")
    policy = CHOKES | {"confirm": {"component": "meter", "param": "percent"}}
    got = (await node(policies=[policy]).preview("lt-well", "adjustable.set_position", {"percent": 40}))["expected"]
    assert got["component"] == "meter" and "signal" not in got  # a policy's own witness goes first
    policy = CHOKES | {"confirm": False}
    assert (await node(policies=[policy]).preview("lt-well", "adjustable.set_position", {"percent": 40}))["expected"] is None


async def test_a_things_own_actions_with_what_a_form_needs() -> None:
    svc = node(policies=[CHOKES, {"name": "locks", "match": {"action": "lock.*"}, "approvals": 1, "approvers": ["owners"],
                                  "own_approval": ["lt-door"]}])
    [choke] = await svc.catalog_for("lt-well", "adam")
    assert choke["allowed"] and choke["policy"] == "chokes"
    [percent] = choke["params"]  # the policy doesn't list ``fast``, which it can do without
    assert percent == {"name": "percent", "label": "percent", "type": "number", "required": True, "unit": "%", "min": 0,
                       "max": 60, "allowed": None, "step": None, "now": None}
    lock, unlock = await svc.catalog_for("lt-door", "adam")
    assert (lock["action"], unlock["label"]) == ("lockable.lock", "Unlock") and lock["own_approval"]
    assert not (await svc.catalog_for("lt-door", "agent:seer"))[0]["own_approval"]
    assert "would" not in lock and "call" not in lock  # those name what is inside the house
    assert await svc.catalog_for("lt-shed") == [] and svc.audit.entries() == []


def test_over_http() -> None:
    with TestClient(create_app(Config.model_validate({}), node(), start=False)) as http:
        names = [a["action"] for a in http.get("/api/catalog").json()]
        assert names[:3] == ["lockable.lock", "lockable.unlock", "switchable.turn_on"]
        assert [a["action"] for a in http.get("/api/catalog", params={"target": "lt-door"}).json()] == names[:2]
        gone = http.get("/api/catalog", params={"target": "lt-nobody"})
        assert gone.status_code == 409 and gone.json()["detail"] == "Lattice doesn't know lt-nobody"
        got = http.post("/commands", json={"target": "lt-door", "action": "lockable.lock", "requested_by": "bea"}).json()
        assert got["state"] == "blocked" and "call" not in got


async def test_lattice_is_asked_each_time_and_a_merged_id_is_refused() -> None:
    def answer(r: httpx.Request) -> httpx.Response:
        if r.url.path.endswith("/lt-gone"):
            return httpx.Response(404)
        if r.url.path.endswith("/lt-broken"):
            return httpx.Response(500)
        return httpx.Response(200, json=Things().all["lt-door"].model_dump() | {"kind": "entity", "class": "reading"})

    things = LatticeThings(LatticeConfig(url="http://lattice", namespace="home"), httpx.MockTransport(answer))
    assert (await things.thing("lt-door")).gives("lockable", "locked") == "lt-door"
    for target, why in [("lt-gone", "doesn't know"), ("lt-broken", "did not answer"), ("lt-old", "is lt-door in Lattice now")]:
        with pytest.raises(CatalogError, match=why):
            await things.thing(target)


def having(**action: Any) -> dict[str, Any]:
    return {"catalog": {"a": {"actions": {"b": {"calls": [{"action": "c.d"}]} | action}}}}


@pytest.mark.parametrize(("change", "why"), [
    ({"lattice": None}, "needs lattice"),
    ({"catalog": {"light": {"actions": {"on": {"calls": [{"action": "light.turn_on"}]}}}}}, "light is an interface here"),
    ({"catalog": {"Lock-able": {"actions": {"lock": {"calls": [{"action": "lock.lock"}]}}}}}, "lowercase"),
    (having(calls=[]), "at least 1"),
    (having(confirm={"signal": "p", "value": True}), "in quotes"),
    (having(confirm={"signal": "p", "param": "x"}), "one of its params"),
    (having(params={"x": {"type": "text", "min": 1}}), "for a number"),
])
def test_a_catalog_that_makes_no_sense_does_not_start(change: dict[str, Any], why: str) -> None:
    raw = yaml.safe_load(EXAMPLE.read_text())
    raw["lattice"]["token"] = ""
    with pytest.raises(ValueError, match=why):
        Config.model_validate(raw | change)
