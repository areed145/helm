"""A thermostat can be asked for a temperature, and shows in its attributes that it took it (#51)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest

from helm.adapters import HomeAssistantAdapter
from helm.bus import MemoryBus
from helm.db import Database, now
from helm.models import Command, CommandState, ConfirmState
from helm.service import HelmService

from .conftest import config

SET = "climate.set_temperature"
LATER = timedelta(seconds=31)
RANGE = {"min": 60, "max": 82}
ALL = {"temperature": RANGE, "target_temp_low": RANGE, "target_temp_high": RANGE}


class Hall:
    """A pretend thermostat, and the last values Relay has of it."""

    def __init__(self, mode: str = "cool", limits: dict[str, Any] | None = None, approvals: int = 0, **targets: Any) -> None:
        self.bus = MemoryBus("helm", "lake")
        self.mode, self.answers = mode, True
        self.sent: list[str] = []
        self.has: dict[str, Any] = {"temperature": None, "target_temp_low": None, "target_temp_high": None, "min_temp": 44.6,
                                    "max_temp": 95.0, "target_temp_step": 0.5} | targets
        self.say(ago=600)

        def home(req: httpx.Request) -> httpx.Response:
            if not self.answers:
                raise httpx.ConnectError("gone")
            if req.url.path == "/api/config":
                return httpx.Response(200, json={"unit_system": {"temperature": "°F"}})
            if req.url.path == "/api/states/climate.hall":
                return httpx.Response(200, json={"state": self.mode, "attributes": self.has})
            self.sent.append(req.url.path)
            return httpx.Response(200, json=[])

        ha = HomeAssistantAdapter("lake", "http://ha", "t", {"ent_HALL": "climate.hall"}, transport=httpx.MockTransport(home))
        cfg = config(policies=[{"name": "heat", "match": {"action": SET}, "approvals": approvals,
                                "limits": ALL if limits is None else limits}])
        self.svc = HelmService(cfg, Database("memory"), self.bus, adapters={"house": ha})

    def say(self, ago: float = 0, quality: str = "good", **targets: Any) -> None:
        """Relay hears of it. Its state has been the same all day, whatever its temperature is set to."""
        self.has = self.has | targets
        shown = {"value": self.mode, "quality": quality, "ref": "climate.hall", "source": "home-assistant",
                 "attributes": self.has, "time": (now() - timedelta(seconds=ago)).isoformat(),
                 "changed": (now() - timedelta(hours=9)).isoformat()}
        self.bus.last = {"ent_HALL": [{"site": "lake", "entity": "ent_HALL", "components": {"climate": shown}, "stale": {}}]}

    async def ask(self, **params: Any) -> Command:
        return await self.svc.request("ent_HALL", SET, params, requested_by="adam")

    def now(self, cmd: Command) -> tuple[ConfirmState, str | None]:
        c = self.svc.get(cmd.id).confirmation
        assert c is not None
        return c.state, c.why


async def test_it_says_which_temperature_it_takes_within_what_it_and_the_policy_allow() -> None:
    [one] = await Hall(temperature=79).svc.actions("ent_HALL")
    assert one["action"] == SET and one["allowed"] and one["expected"] is None
    assert one["params"] == [{"name": "temperature", "min": 60, "max": 82, "step": 0.5, "unit": "°F", "allowed": None, "now": 79}]
    [both] = await Hall("heat_cool", target_temp_low=60, target_temp_high=82).svc.actions("ent_HALL")
    assert [(p["name"], p["now"]) for p in both["params"]] == [("target_temp_low", 60), ("target_temp_high", 82)]
    [wide] = await Hall(temperature=79, limits={"temperature": {}}).svc.actions("ent_HALL")
    assert (wide["params"][0]["min"], wide["params"][0]["max"]) == (44.6, 95.0)


@pytest.mark.parametrize(("hall", "why"), [
    (Hall("off"), "it is off, so it has no temperature to set"),
    (Hall("unavailable"), "it is unavailable, so it has no temperature to set"),
    (Hall(temperature=79, limits={}), "the policy doesn't list temperature under limits, so it can't be sent"),
    (Hall(temperature=79, limits=ALL | {"hold": {"required": True}}), "hold is required"),
    (Hall(temperature=79, limits={"temperature": {"min": 96}}), "the policy allows no temperature that it can be set to"),
])
async def test_it_says_why_no_temperature_can_be_asked_for(hall: Hall, why: str) -> None:
    [one] = await hall.svc.actions("ent_HALL")
    assert not one["allowed"] and one["reasons"] == [why]


async def test_a_house_that_does_not_answer_says_so_and_a_hold_shows() -> None:
    hall = Hall(temperature=79)
    await hall.svc.hold("cal", target="ent_HALL", reason="the fitter is here")
    assert (await hall.svc.actions("ent_HALL"))[0]["reasons"] == ["ent_HALL is on hold by cal: the fitter is here"]
    hall.answers = False
    assert "did not say what it is set to" in (await hall.svc.actions("ent_HALL"))[0]["reasons"][1]


async def test_a_temperature_is_confirmed_by_what_the_thermostat_says_after_it() -> None:
    hall = Hall(temperature=79)
    c = await hall.ask(temperature=72)
    assert c.state is CommandState.SUCCEEDED and await hall.svc.confirm() == []
    hall.say(ago=60, temperature=72)  # a report from before
    assert await hall.svc.confirm() == []
    hall.say(temperature=72.0)
    assert await hall.svc.confirm() == [c.id] and hall.now(c) == (ConfirmState.CONFIRMED, None)
    await hall.svc.outbox.flush()
    last = hall.bus.published[-1]
    assert last.data["saw"] == {"temperature": 72.0} and last.data["expected"] == {"ref": "climate.hall",
                                                                                 "attributes": {"temperature": 72}}


async def test_a_temperature_that_does_not_take_is_not() -> None:
    hall = Hall(temperature=79)
    c = await hall.ask(temperature=72)
    hall.say(current_temperature=80)  # it says something else, and is still set to 79
    assert await hall.svc.confirm() == [] and await hall.svc.confirm(now() + LATER) == [c.id]
    assert hall.now(c) == (ConfirmState.UNCONFIRMED, "climate.hall is at temperature 79, not at temperature 72")
    gone = Hall(temperature=79)
    c = await gone.ask(temperature=72)
    gone.say(temperature=None)
    await gone.svc.confirm(now() + LATER)
    assert gone.now(c) == (ConfirmState.UNCONFIRMED, "climate.hall is at no temperature, not at temperature 72")


async def test_both_ends_must_show() -> None:
    hall = Hall("heat_cool", target_temp_low=60, target_temp_high=82)
    c = await hall.ask(target_temp_low=65, target_temp_high=75)
    hall.say(target_temp_low=65)
    assert await hall.svc.confirm() == []
    hall.say(target_temp_high=75)
    assert await hall.svc.confirm() == [c.id] and hall.now(c)[0] is ConfirmState.CONFIRMED


async def test_what_it_was_set_to_already_waits_for_the_deadline() -> None:
    hall = Hall(temperature=72)
    c = await hall.ask(temperature=72)
    hall.say(current_temperature=71)  # said again, with the setting it had: an earlier command may still change it
    assert await hall.svc.confirm() == [] and await hall.svc.confirm(now() + LATER) == [c.id]
    assert hall.now(c) == (ConfirmState.CONFIRMED, "it was already so")


@pytest.mark.parametrize(("params", "why"), [
    ({}, "it takes temperature as it is now, not nothing"),
    ({"target_temp_low": 65, "target_temp_high": 75},
     "it takes temperature as it is now, not target_temp_low and target_temp_high"),
    ({"temperature": 96}, "temperature=96 is not something it can be set to: it takes 44.6 to 95.0"),
    ({"temperature": 10**400}, "temperature is not a number it can be set to"),
    ({"temperature": 72.3}, "temperature=72.3 is not in steps of 0.5"),
    ({"temperature": 72, "hvac_mode": "heat"}, "climate.set_temperature sets no mode: ask for climate.set_hvac_mode"),
])
async def test_what_it_cannot_take_as_it_is_now_is_refused(params: dict[str, Any], why: str) -> None:
    hall = Hall(temperature=79, limits={"temperature": {}, "target_temp_low": {}, "target_temp_high": {}, "hvac_mode": {}})
    c = await hall.ask(**params)
    assert c.state is CommandState.BLOCKED and c.reasons == [why] and hall.sent == []


async def test_a_low_above_its_high_is_refused() -> None:
    c = await Hall("heat_cool", target_temp_low=60, target_temp_high=82).ask(target_temp_low=75, target_temp_high=70)
    assert c.reasons == ["target_temp_low must be below target_temp_high"]


async def test_a_mode_that_changed_while_it_waited_stops_it() -> None:
    """One temperature, for a thermostat that has come to hold two, would become a pair nobody checked against the limits."""
    hall = Hall(temperature=79, approvals=1)
    c = await hall.ask(temperature=82)
    assert c.state is CommandState.PENDING
    hall.mode = "heat_cool"
    hall.say(temperature=None, target_temp_low=60, target_temp_high=82)
    c = await hall.svc.approve(c.id, "bea")
    assert c.state is CommandState.FAILED and "it takes target_temp_low and target_temp_high as it is now" in c.reasons[0]
    assert hall.sent == []
