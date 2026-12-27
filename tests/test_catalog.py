"""The catalog: actions by interface, previewed on whatever has it, and never carried out for now (areed145/relay#81)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from fastmcp import Client

from helm.app import create_app
from helm.bus import MemoryBus
from helm.catalog import CatalogError, LatticeTargets, Target
from helm.cli import main
from helm.config import Config
from helm.db import Database
from helm.mcp_server import build_server
from helm.models import CommandState
from helm.reach import LatticeConfig
from helm.service import HelmService

EXAMPLE = Path(__file__).parent.parent / "examples" / "helm.home.yaml"
VALVE = {"label": "Can be opened in part", "actions": {"set_position": {
    "params": {"percent": {"type": "number", "min": 0, "max": 100, "unit": "%"}, "fast": {"type": "boolean", "required": False}},
    "confirm": {"signal": "position", "param": "percent", "tolerance": 2}, "calls": [{"action": "choke.set"}]}}}


def one(target: str, interface: str, signal: str, by: str | None = None, **attributes: Any) -> Target:
    return Target(id=target, name=target.removeprefix("lt-"), interfaces=[interface], attributes=attributes,
                 signals={interface: {signal: [{"id": by or target}]}})


class Targets:
    def __init__(self) -> None:
        self.all = {t.id: t for t in [
            one("lt-door", "lockable", "locked", domain="lock"), one("lt-porch", "switchable", "power", domain="light"),
            one("lt-plug", "switchable", "power", domain="switch"), one("lt-siren", "switchable", "power", domain="siren"),
            one("lt-well", "adjustable", "position", by="lt-well-position"), Target(id="lt-shed", name="Shed")]}

    async def look_up(self, target: str) -> Target:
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
    return HelmService(Config.model_validate(raw | over), Database("memory"), bus, targets=Targets())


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
    (says("unlocked", quality="bad"), "its last value, unlocked, is bad"),
    (says("unlocked", quality="uncertain"), "is uncertain"), ([{"site": "lake"}], "Relay did not answer (KeyError)"),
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
    svc = HelmService(node().file, before.db, before.bus, targets=Targets())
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


def offered(param: dict[str, Any], limit: dict[str, Any]) -> HelmService:
    act = {"params": {"level": param}, "calls": [{"action": "choke.set"}]}
    return node(catalog={"adjustable": {"actions": {"set": act}}},
                policies=[{"name": "p", "match": {"action": "choke.set"}, "limits": {"level": limit}}])


@pytest.mark.parametrize(("param", "limit", "allowed"), [
    ({"type": "text", "allowed": ["low", "mid"]}, {"allowed": ["mid", "high"]}, ["mid"]),
    ({"type": "text", "allowed": ["low"]}, {"allowed": ["high"]}, []),
    ({"type": "number", "allowed": [40, 90]}, {"max": 50}, [40]),
    ({"type": "number", "allowed": [90]}, {"max": 50}, []),
    ({"type": "number", "max": 50}, {"allowed": [40, 90]}, [40]),
    ({"type": "text", "allowed": ["low"]}, {}, ["low"]),
])
async def test_a_form_offers_only_what_could_be_sent(param: dict[str, Any], limit: dict[str, Any], allowed: list[Any]) -> None:
    svc = offered(param, limit)
    [act] = await svc.catalog_for("lt-well")
    assert act["params"][0]["allowed"] == allowed and act["allowed"] is bool(allowed)
    for v in allowed:
        assert (await svc.preview("lt-well", "adjustable.set", {"level": v}))["allowed"]


@pytest.mark.parametrize("param", [{"allowed": [90]}, {"min": 60}])
async def test_a_value_it_can_do_without_is_left_out_when_none_would_do(param: dict[str, Any]) -> None:
    [act] = await offered({"type": "number", "required": False} | param, {"max": 50}).catalog_for("lt-well")
    assert act["allowed"] and act["params"] == []
    [act] = await offered({"type": "number"} | param, {"max": 50}).catalog_for("lt-well")
    assert act["reasons"] == ["the policy allows no level that it can be set to"]


def test_a_sign_in_that_may_only_look_has_no_approval_of_its_own() -> None:
    policy = {"name": "locks", "match": {"action": "lock.*"}, "approvals": 1, "approvers": ["owners"],
              "own_approval": ["lt-door"]}
    callers = [{"name": "adam", "token": "all"}, {"name": "bea", "token": "look", "may": []}]
    svc = node(policies=[policy], roles={"adam": ["owners"], "bea": ["owners"]})
    with TestClient(create_app(Config.model_validate({"http": {"callers": callers}}), svc, start=False)) as http:
        for token, own in (("all", True), ("look", False)):
            got = http.get("/api/catalog", params={"target": "lt-door"}, headers={"Authorization": f"Bearer {token}"}).json()
            assert got[0]["own_approval"] is own


async def test_a_value_the_policy_requires_is_required() -> None:
    [act] = await offered({"type": "number", "required": False}, {"required": True}).catalog_for("lt-well")
    assert act["params"][0]["required"]


async def test_a_hold_shows_in_every_answer() -> None:
    svc = node(policies=[CHOKES])
    for target in ("lt-well", "lt-door"):
        await svc.hold("bea", target=target, reason="painting")
    door = (await svc.preview("lt-door", "lockable.lock"))["reasons"]
    assert any("painting" in r for r in door)
    assert any("painting" in r for r in (await svc.catalog_for("lt-well"))[0]["reasons"])
    nowhere = {"adjustable": {"actions": {"set": VALVE["actions"]["set_position"]  # type: ignore[index]
                                          | {"calls": [{"action": "choke.set", "where": {"make": ["x"]}}]}}}}
    svc = node(catalog=nowhere)
    await svc.hold("bea", target="lt-well", reason="painting")
    [act] = await svc.catalog_for("lt-well")
    assert not act["allowed"] and "painting" in act["reasons"][0] and "no call" in act["reasons"][1]


async def test_what_must_be_so_first_is_read_from_the_reading_that_gives_it() -> None:
    needs = [{"signal": "position", "is": [0]}]
    svc = node(policies=[CHOKES], catalog={"adjustable": {"actions": {
        "set_position": VALVE["actions"]["set_position"] | {"needs": needs}}}})  # type: ignore[index]
    last(svc)["lt-well-position"] = says("0.0")
    assert (await svc.catalog_for("lt-well"))[0]["allowed"]
    last(svc)["lt-well-position"] = says("12")
    assert (await svc.catalog_for("lt-well"))[0]["reasons"] == ["adjustable.set_position needs position to be 0, and it is 12"]
    svc.targets.all["lt-well"].signals["adjustable"]["position"].append({"id": "lt-other"})  # type: ignore[union-attr]
    assert "Lattice has no one thing that gives it" in (await svc.catalog_for("lt-well"))[0]["reasons"][0]


async def test_a_policys_own_tolerance_goes_first() -> None:
    svc = node(policies=[CHOKES | {"confirm": {"tolerance": 5}}])
    assert (await svc.preview("lt-well", "adjustable.set_position", {"percent": 40}))["expected"]["tolerance"] == 5


async def test_the_audit_log_says_which_call_a_preview_was_of() -> None:
    svc = node()
    await svc.preview("lt-door", "lockable.lock")
    await svc.preview("lt-porch", "light.turn_on")
    named = {e["detail"]["action"]: e["detail"].get("call") for e in svc.audit.entries()}
    assert named == {"lockable.lock": "lock.lock", "light.turn_on": None}


async def test_an_interface_cannot_take_the_name_of_an_adapters_own_actions() -> None:
    """Else ``valve.open_valve`` would stop working the day a catalog came with an interface called valve (found in review)."""
    ha = {"house": {"type": "homeassistant", "url": "http://ha", "token": "t", "entities": {"lt-v": "valve.main"}}}
    with pytest.raises(ValueError, match="adapter 'house' has actions of its own that start with valve"):
        node(catalog={"valve": VALVE}, adapters=ha)
    assert node(adapters=ha).catalog.covers("lockable.lock")


async def test_over_mcp() -> None:
    svc = node()
    async with Client(build_server(svc)) as mcp:
        assert len((await mcp.call_tool("catalog", {})).data) == 5
        assert len((await mcp.call_tool("catalog", {"target": "lt-door"})).data) == 2
        got = await mcp.call_tool("request_command", {"target": "lt-door", "action": "lockable.lock", "reason": "night"})
        assert got.data["state"] == "blocked" and logged(svc) == []


def test_on_the_command_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("helm.app.build_service", lambda cfg: node())
    main(["catalog", "lt-door"])
    assert [a["action"] for a in json.loads(capsys.readouterr().out)] == ["lockable.lock", "lockable.unlock"]
    main(["catalog"])
    assert len(json.loads(capsys.readouterr().out)) == 5
    with pytest.raises(SystemExit, match="Lattice doesn't know lt-nobody"):
        main(["catalog", "lt-nobody"])


def test_own_approval_goes_by_the_role_of_whoever_asks_over_http() -> None:
    policy = {"name": "locks", "match": {"action": "lock.*"}, "approvals": 1, "approvers": ["owners"],
              "own_approval": ["lt-door"]}
    with TestClient(create_app(Config.model_validate({}), node(policies=[policy]), start=False)) as http:
        for by, own in (("adam", True), ("bea", False)):
            assert http.get("/api/catalog", params={"target": "lt-door", "by": by}).json()[0]["own_approval"] is own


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
        return httpx.Response(200, json=Targets().all["lt-door"].model_dump() | {"kind": "entity", "class": "reading"})

    targets = LatticeTargets(LatticeConfig(url="http://lattice", namespace="home"), httpx.MockTransport(answer))
    assert (await targets.look_up("lt-door")).gives("lockable", "locked") == "lt-door"
    for target, why in [("lt-gone", "doesn't know"), ("lt-broken", "did not answer"), ("lt-old", "is lt-door in Lattice now")]:
        with pytest.raises(CatalogError, match=why):
            await targets.look_up(target)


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
    (having(params={"x": {"type": "number", "min": 2, "max": 1}}), "min is above max"),
    (having(params={"x": {"type": "number", "max": float("inf")}}), "finite"),
    (having(params={"x": {"type": "integer", "allowed": [1, 2.5]}}), "2.5, which it can't be"),
])
def test_a_catalog_that_makes_no_sense_does_not_start(change: dict[str, Any], why: str) -> None:
    raw = yaml.safe_load(EXAMPLE.read_text())
    raw["lattice"]["token"] = ""
    with pytest.raises(ValueError, match=why):
        Config.model_validate(raw | change)
