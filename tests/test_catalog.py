"""The catalog: actions by interface, previewed and carried out on whatever has it (areed145/relay#81)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from fastmcp import Client
from rich.console import Console

from helm.app import create_app
from helm.bus import MemoryBus
from helm.catalog import Catalog, CatalogError, CatalogParam, LatticeTargets, Target
from helm.cli import main
from helm.config import Config
from helm.console import command_view
from helm.db import Database
from helm.mcp_server import build_server
from helm.models import CommandState, ConfirmState
from helm.reach import LatticeConfig
from helm.service import CommandError, HelmService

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


async def test_a_light_is_switched_by_its_own_adapters_action() -> None:
    svc = node()
    cmd = await svc.request("lt-porch", "switchable.turn_on", requested_by="bea")
    assert cmd.state is CommandState.SUCCEEDED and (cmd.action, cmd.call) == ("switchable.turn_on", "light.turn_on")
    assert logged(svc) == [{"target": "lt-porch", "action": "light.turn_on", "params": {}}]
    said = {e["event"]: e["detail"].get("call") for e in svc.audit.entries(cmd.id)}
    assert said == {"requested": "light.turn_on", "started": "light.turn_on", "succeeded": None}


async def test_a_lock_waits_for_its_approval_and_then_runs() -> None:
    svc = node()
    cmd = await svc.request("lt-door", "lockable.unlock", requested_by="bea")
    assert cmd.state is CommandState.PENDING and cmd.policy == "locks" and logged(svc) == []
    assert (await svc.standing(cmd.id))["checks"]["looks_at"] == ["locked is locked or unlocked"]
    for by in ("bea", "agent:seer"):
        with pytest.raises(CommandError):
            await svc.approve(cmd.id, by)
    assert (await svc.approve(cmd.id, "adam")).state is CommandState.SUCCEEDED
    assert [c["action"] for c in logged(svc)] == ["lock.unlock"]


@pytest.mark.parametrize(("target", "action", "params", "why"), [
    ("lt-door", "lockable.open", {}, "lockable has no action 'open': it has lock and unlock"),
    ("lt-porch", "lockable.lock", {}, "porch is not lockable"), ("lt-nobody", "lockable.lock", {}, "Lattice doesn't know"),
    ("lt-siren", "switchable.turn_on", {}, "no call for switchable.turn_on"),
    ("lt-well", "adjustable.set_position", {"percent": 101}, "percent=101 is above 100"),
    ("lt-well", "adjustable.set_position", {}, "percent is required"),
    ("lt-porch", "switchable.turn_on", {"flash": "long"}, "it takes no flash"),
])
async def test_what_the_catalog_refuses_never_runs(target: str, action: str, params: dict[str, Any], why: str) -> None:
    svc = node(policies=[{"name": "all", "limits": {"percent": {}, "flash": {}}}])  # the widest policy, with no approval
    cmd = await svc.request(target, action, params, requested_by="bea")
    assert cmd.state is CommandState.BLOCKED and any(why in r for r in cmd.reasons) and logged(svc) == []


@pytest.mark.parametrize(("target", "action", "params", "state", "why"), [
    ("lt-door", "lockable.lock", {}, "jammed", "it is jammed"),
    ("lt-door", "lockable.lock", {"code": 1}, "locked", "it takes no code"),
])
async def test_nobody_is_asked_to_approve_what_can_not_run(target: str, action: str, params: dict[str, Any], state: str,
                                                          why: str) -> None:
    svc = node()  # locks take an approval
    last(svc)["lt-door"] = says(state)
    cmd = await svc.request(target, action, params, requested_by="bea")
    assert cmd.state is CommandState.BLOCKED and any(why in r for r in cmd.reasons)


async def test_the_rate_holds_for_several_at_once() -> None:
    """Each used to count before the others had started, while it waited for Lattice (found in review)."""
    lights = {"name": "lights", "match": {"action": "light.*"}, "max_per_hour": 1}
    locks = {"name": "locks", "match": {"action": "lock.*"}, "approvals": 1, "max_per_hour": 1}
    svc = node(policies=[lights, locks])
    quick = svc.targets.look_up  # type: ignore[union-attr]

    async def slow(target: str) -> Target:
        await asyncio.sleep(0.02)
        return await quick(target)

    svc.targets.look_up = slow  # type: ignore[union-attr, method-assign]
    await asyncio.gather(*(svc.request("lt-porch", "switchable.turn_on", requested_by="bea") for _ in range(4)))
    waiting = [await svc.request("lt-door", "lockable.lock", requested_by="bea") for _ in range(3)]
    await asyncio.gather(*(svc.approve(c.id, "adam") for c in waiting))
    assert [c["action"] for c in logged(svc)] == ["light.turn_on", "lock.lock"]


async def test_a_jammed_lock_is_not_locked() -> None:
    svc = node(policies=[{"name": "all"}])
    last(svc)["lt-door"] = says("jammed")
    cmd = await svc.request("lt-door", "lockable.lock", requested_by="bea")
    assert cmd.state is CommandState.BLOCKED and "it is jammed" in cmd.reasons[0] and logged(svc) == []


def jams(svc: HelmService) -> None:
    last(svc)["lt-door"] = says("jammed")


def leaves_the_catalog(svc: HelmService) -> None:
    svc.catalog = Catalog({})


def is_a_bolt_now(svc: HelmService) -> None:
    svc.catalog.interfaces["lockable"].actions["lock"].calls[0].action = "bolt.shut"


def is_no_lock_now(svc: HelmService) -> None:
    svc.targets.all["lt-door"].interfaces = []  # type: ignore[union-attr]


def takes_a_value_now(svc: HelmService) -> None:
    svc.catalog.interfaces["lockable"].actions["lock"].params["code"] = CatalogParam(type="text")


def is_not_in_lattice_now(svc: HelmService) -> None:
    svc.targets.all.clear()  # type: ignore[union-attr]


@pytest.mark.parametrize(("change", "why"), [
    (jams, "it is jammed"), (leaves_the_catalog, "is not in the catalog now"),
    (is_a_bolt_now, "calls bolt.shut there now, not lock.lock"),
    (is_no_lock_now, "door is not lockable"), (takes_a_value_now, "code is required"),
    (is_not_in_lattice_now, "doesn't know lt-door"),
])
async def test_it_is_all_checked_again_just_before_it_runs(change: Callable[[HelmService], None], why: str) -> None:
    svc = node()
    cmd = await svc.request("lt-door", "lockable.lock", requested_by="bea")
    assert cmd.state is CommandState.PENDING
    change(svc)
    assert any(why in r for r in (await svc.standing(cmd.id))["checks"]["stops"])
    got = await svc.approve(cmd.id, "adam")
    assert got.state is CommandState.BLOCKED and any(why in r for r in got.reasons) and logged(svc) == []


async def test_it_is_confirmed_on_the_reading_that_gives_the_signal() -> None:
    svc = node(policies=[CHOKES])
    last(svc)["lt-well-position"] = says("10")
    cmd = await svc.request("lt-well", "adjustable.set_position", {"percent": 40}, requested_by="bea")
    assert cmd.expected and (cmd.expected.entity, cmd.expected.signal, cmd.expected.value) == ("lt-well-position", "position", 40)
    assert await svc.confirm() == []  # still at 10
    later = (datetime.now(UTC) + timedelta(seconds=1)).isoformat()
    last(svc)["lt-well"] = says("40", time=later)  # not the reading that shows it
    assert await svc.confirm() == []
    last(svc)["lt-well-position"] = says("39", time=later)
    assert await svc.confirm() == [cmd.id]
    done = svc.get(cmd.id).confirmation
    assert done and done.state is ConfirmState.CONFIRMED and done.saw == "39"


async def test_the_rate_is_one_for_both_names() -> None:
    lights = {"name": "lights", "match": {"action": "light.*"}, "max_per_hour": 1}
    for first, then in (("light.turn_on", "switchable.turn_on"), ("switchable.turn_on", "light.turn_on")):
        svc = node(policies=[lights])
        assert (await svc.request("lt-porch", first, requested_by="bea")).state is CommandState.SUCCEEDED
        got = await svc.request("lt-porch", then, requested_by="bea")
        assert got.state is CommandState.BLOCKED and got.reasons == ["more than 1 per hour on lt-porch"], first


async def test_a_pretend_house_gets_its_own_words_and_shows_it() -> None:
    """The lake house's lock from end to end, with a Home Assistant that locks when it is told to."""
    sent: list[tuple[str, Any]] = []

    def house(r: httpx.Request) -> httpx.Response:
        sent.append((r.url.path, json.loads(r.content)))
        last(svc)["lt-door"] = says("locked", ref="lock.front", time=(datetime.now(UTC) + timedelta(seconds=1)).isoformat())
        return httpx.Response(200, json=[])

    svc = node(adapters={"house": {"type": "homeassistant", "url": "http://ha", "token": "t",
                                   "entities": {"lt-door": "lock.front"}}})
    svc.adapters["house"].transport = httpx.MockTransport(house)  # type: ignore[attr-defined]
    last(svc)["lt-door"] = says("unlocked", ref="lock.front")
    cmd = await svc.request("lt-door", "lockable.lock", requested_by="bea")
    assert cmd.acts_on == "lock.front" and cmd.expected and cmd.expected.ref == "lock.front" and sent == []
    await svc.approve(cmd.id, "adam")
    assert sent == [("/api/services/lock/lock", {"entity_id": "lock.front"})]
    assert await svc.confirm() == [cmd.id]
    done = svc.get(cmd.id).confirmation
    assert done and done.state is ConfirmState.CONFIRMED


async def test_buttons_come_from_the_catalog_and_each_thing_is_listed_once() -> None:
    ha = {"house": {"type": "homeassistant", "url": "http://ha", "token": "t",
                    "entities": {"lt-door": "lock.front", "lt-porch": "light.porch"}}}
    svc = node(adapters=ha)
    assert [a["action"] for a in await svc.actions("lt-door", "adam")] == ["lockable.lock", "lockable.unlock"]
    svc.targets.all.clear()  # type: ignore[union-attr]  # Lattice is away: the adapter's own can still be asked for
    assert [a["action"] for a in await svc.actions("lt-porch")] == ["light.turn_on", "light.turn_off"]
    only = {"switchable": {"actions": {"turn_on": {"calls": [{"action": "light.turn_on"}]}}}}
    svc = node(adapters=ha, catalog=only)
    assert [a["action"] for a in await svc.actions("lt-porch")] == ["switchable.turn_on", "light.turn_off"]
    assert all("would" not in a and "adapter" not in a for a in await svc.actions("lt-porch"))


WARM = {"label": "Can be set to a temperature", "actions": {"set": {
    "params": {"temperature": {"type": "number", "min": 40, "max": 95}}, "confirm": {"signal": "power", "param": "temperature"},
    "calls": [{"action": "climate.set_temperature"}]}}}


def warm(mode: str, **has: Any) -> HelmService:
    def home(r: httpx.Request) -> httpx.Response:
        if r.url.path == "/api/config":
            return httpx.Response(200, json={"unit_system": {"temperature": "°F"}})
        says = {"min_temp": 60, "max_temp": 80, "target_temp_step": 1} | has
        return httpx.Response(200, json={"state": mode, "attributes": says})

    svc = node(catalog={"warmable": WARM}, adapters={"house": {
        "type": "homeassistant", "url": "http://ha", "token": "t", "entities": {"lt-hall": "climate.hall"}}},
        policies=[{"name": "heat", "match": {"action": "climate.*"}, "limits": {"temperature": {"max": 75, "required": True}}}])
    svc.adapters["house"].transport = httpx.MockTransport(home)  # type: ignore[attr-defined]
    svc.targets.all |= {t: one(t, "warmable", "power") for t in ("lt-hall", "lt-oven")}  # type: ignore[union-attr]
    return svc


async def test_a_form_shows_what_the_equipment_takes_now() -> None:
    [a] = await warm("heat", temperature=68).actions("lt-hall")
    [p] = a["params"]
    assert a["action"] == "warmable.set" and a["allowed"]
    assert (p["min"], p["max"], p["now"], p["step"], p["unit"]) == (60, 75, 68, 1, "°F")
    [a] = await warm("off").actions("lt-hall")
    assert not a["allowed"] and a["reasons"] == ["it is off, so it has no temperature to set"]
    [a] = await warm("heat_cool", target_temp_low=65, target_temp_high=72).actions("lt-hall")
    assert a["reasons"] == ["it takes target_temp_low and target_temp_high as it is now"]
    assert await warm("heat", temperature=68).actions("lt-oven") == []  # nothing that Home Assistant knows


async def test_what_the_adapter_expects_of_attributes_is_kept() -> None:
    got = await warm("heat", temperature=68).preview("lt-hall", "warmable.set", {"temperature": 70})
    assert got["allowed"] and got["expected"]["attributes"] == {"temperature": 70}


async def test_without_lattice_there_is_no_button_for_what_needs_something_first() -> None:
    svc = node(adapters={"house": {"type": "homeassistant", "url": "http://ha", "token": "t",
                                   "entities": {"lt-door": "lock.front"}}},
               policies=[{"name": "locks", "match": {"action": "lock.*"}}])
    svc.targets.all.clear()  # type: ignore[union-attr]
    got = await svc.actions("lt-door")
    assert [(a["action"], a["allowed"], a["reasons"]) for a in got] == [
        (f"lock.{v}", False, ["Lattice doesn't know lt-door"]) for v in ("lock", "unlock")]


async def test_the_adapters_own_does_not_stand_in_for_one_that_needs_something_first() -> None:
    svc = node(adapters={"house": {"type": "homeassistant", "url": "http://ha", "token": "t",
                                   "entities": {"lt-door": "lock.front", "lt-porch": "light.porch"}}},
               policies=[{"name": "all", "limits": {"code": {}}}])
    svc.catalog.interfaces["lockable"].actions["unlock"].params["code"] = CatalogParam(type="text")
    assert [a["action"] for a in await svc.actions("lt-door")] == ["lockable.lock"]  # a form can't ask for the code
    svc.targets.all.clear()  # type: ignore[union-attr]
    assert [a["allowed"] for a in await svc.actions("lt-porch")] == [True, True]  # a light needs nothing first


async def test_a_choice_the_equipment_does_not_take_is_not_offered() -> None:
    svc = warm("heat", temperature=68)
    param = svc.catalog.interfaces["warmable"].actions["set"].params["temperature"]
    param.allowed = [50, 70]
    [a] = await svc.actions("lt-hall")
    assert a["allowed"] and a["params"][0]["allowed"] == [70]
    param.allowed = [50]
    assert (await svc.actions("lt-hall"))[0]["reasons"] == ["the equipment takes no temperature that is allowed"]
    param.allowed, param.max = None, 55
    assert (await svc.actions("lt-hall"))[0]["reasons"] == ["the equipment takes no temperature that is allowed"]


async def test_a_hold_is_named_also_when_the_catalog_refuses() -> None:
    svc = node()
    await svc.hold("bea", target="lt-door", reason="painting")
    held, why = (await svc.request("lt-door", "lockable.open", requested_by="bea")).reasons
    assert "painting" in held and "no action 'open'" in why


async def test_what_was_not_seen_is_named_by_its_signal() -> None:
    svc = node(policies=[CHOKES | {"confirm": {"within": "1s"}}])
    last(svc)["lt-well-position"] = says("10")
    cmd = await svc.request("lt-well", "adjustable.set_position", {"percent": 40}, requested_by="bea")
    await svc.confirm(datetime.now(UTC) + timedelta(minutes=1))
    done = svc.get(cmd.id).confirmation
    assert done and done.why == "position is 10, not 40, give or take 2"


async def test_whoever_approves_sees_the_call() -> None:
    svc = node()
    cmd = await svc.request("lt-door", "lockable.lock", requested_by="bea")
    [row] = await svc.shown([cmd])
    assert row["call"] == "lock.lock"
    screen = Console(width=100, file=StringIO())
    screen.print(command_view(row | {"audit": []}))
    assert "calls" in (text := screen.file.getvalue()) and "lock.lock" in text  # type: ignore[attr-defined]


async def test_a_form_is_asked_for_what_is_needed_only() -> None:
    svc = node(policies=[CHOKES | {"limits": {"percent": {}, "fast": {}}}])
    [a] = await svc.actions("lt-well")
    assert [p["name"] for p in a["params"]] == ["percent"]
    assert [p["name"] for p in (await svc.catalog_for("lt-well"))[0]["params"]] == ["percent", "fast"]
    svc.catalog.interfaces["adjustable"].actions["set_position"].params["fast"].required = True
    assert (await svc.actions("lt-well"))[0]["params"][1]["allowed"] == [True, False]
    svc.catalog.interfaces["adjustable"].actions["set_position"].params["fast"].type = "text"
    assert await svc.actions("lt-well") == []


async def test_one_waiting_from_before_the_catalog_is_not_carried_out_either() -> None:
    before = node(catalog={})  # with the same policies, so only the catalog stands in its way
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
    assert got["component"] == "meter" and got["signal"] is None  # a policy's own witness goes first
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
        assert got.data["state"] == "pending" and got.data["call"] == "lock.lock" and logged(svc) == []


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
        assert (got["state"], got["call"]) == ("pending", "lock.lock")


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
