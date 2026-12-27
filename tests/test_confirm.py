"""A command is confirmed when the world shows it took effect, and not before (relay#56)."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from email.utils import format_datetime
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from helm.adapters import HomeAssistantAdapter
from helm.bus import MemoryBus
from helm.confirm import PATIENCE, same
from helm.db import Database, now
from helm.models import Command, CommandState, ConfirmState
from helm.policy import Confirm, Policy
from helm.service import HelmService

from .conftest import config

LATER = timedelta(seconds=31)


class House:
    """A pretend Home Assistant and the last values Relay has of it: a lock that turns, or jams."""

    def __init__(self, db: Database | None = None, lock: str = "unlocked", ahead: float | None = None, **policy: Any) -> None:
        self.bus = MemoryBus("helm", "lake")
        self.n, self.sent, self.ahead = 0, 0, ahead or 0
        self.say(lock, ago=600)

        def turn(req: httpx.Request) -> httpx.Response:
            self.sent += 1
            there = {} if ahead is None else {"Date": format_datetime(now() + timedelta(seconds=ahead), usegmt=True)}
            return httpx.Response(200, json=[], headers=there)

        ha = HomeAssistantAdapter("lake", "http://ha", "t", {"ent_DOOR": "lock.front"}, transport=httpx.MockTransport(turn))
        cfg = config(policies=[{"name": "locks", "match": {"action": "lock.*"}, **policy}])
        self.svc = HelmService(cfg, db or Database("memory"), self.bus, adapters={"house": ha})

    def say(self, value: str, quality: str = "good", component: str = "lock", ref: str = "lock.front",
            ago: float = 0, changed: float | None = None, source: str = "home-assistant") -> None:
        """``ago`` is when it was said, and ``changed`` when it came to be so, in seconds before now by the site's clock."""
        self.n += 1
        shown = {"value": value, "quality": quality, "ref": ref, "message": f"m{self.n}", "source": source}
        there = now() + timedelta(seconds=self.ahead if source == "home-assistant" else 0)
        shown["time"] = (there - timedelta(seconds=ago)).isoformat()
        if changed is not None:
            shown["changed"] = (there - timedelta(seconds=changed)).isoformat()
        had = (self.bus.last or {}).get("ent_DOOR") or [{"site": "lake", "entity": "ent_DOOR", "components": {}, "stale": {}}]
        had[0]["components"][component] = shown
        self.bus.last = {"ent_DOOR": had}

    async def ask(self, action: str = "lock.lock", **params: Any) -> Command:
        return await self.svc.request("ent_DOOR", action, params, requested_by="adam")

    def now(self, cmd: Command) -> tuple[ConfirmState, str | None]:
        c = self.svc.get(cmd.id).confirmation
        assert c is not None
        return c.state, c.why


async def test_a_lock_that_turns_is_confirmed_and_one_that_jams_is_not() -> None:
    house = House()
    c = await house.ask()
    assert house.now(c) == (ConfirmState.WAITING, None) and await house.svc.confirm() == []
    house.say("locked")
    assert await house.svc.confirm() == [c.id] and house.now(c) == (ConfirmState.CONFIRMED, None)

    house.say("unlocked")
    jam = await house.ask()
    house.say("jammed")
    assert await house.svc.confirm() == []  # it may still turn
    assert await house.svc.confirm(now() + LATER) == [jam.id] and await house.svc.confirm(now() + LATER) == []
    assert house.now(jam) == (ConfirmState.UNCONFIRMED, "lock.front is jammed, not locked")
    assert house.sent == 2  # and never again
    await house.svc.outbox.flush()
    said = [e for e in house.bus.published if e.entities == ["ent_DOOR"]]
    assert [e.kind.rsplit(".")[-1] for e in said] == ["requested", "started", "succeeded", "confirmed",
                                                      "requested", "started", "succeeded", "unconfirmed"]
    assert said[-1].correlation == jam.correlation and said[-1].data["saw"] == "jammed"
    assert house.svc.audit.entries(jam.id)[-1]["event"] == "unconfirmed"


async def test_what_was_there_before_proves_nothing_until_time_is_up() -> None:
    house = House(lock="locked")  # the unlock just before this may not have been heard of yet
    c = await house.ask()
    assert await house.svc.confirm() == []
    house.say("unlocked")
    assert await house.svc.confirm() == []
    house.say("locked")
    assert await house.svc.confirm() == [c.id]
    again = await house.ask()  # locked already, and nothing changes
    assert await house.svc.confirm() == []
    assert await house.svc.confirm(now() + LATER) == [again.id]
    assert house.now(again) == (ConfirmState.CONFIRMED, "it was already so")


@pytest.mark.parametrize("quality", ["uncertain", "bad"])
async def test_an_old_value_that_may_not_hold_confirms_nothing(quality: str) -> None:
    house = House()
    house.say("locked", quality, ago=60)
    c = await house.ask()
    await house.svc.confirm(now() + LATER)
    assert house.now(c) == (ConfirmState.UNCONFIRMED, f"lock.front was last locked, and that value is {quality}")


async def test_not_hearing_is_not_confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    house = House()
    house.bus.last = {}
    c = await house.ask()
    await house.svc.confirm(now() + LATER)
    assert house.now(c) == (ConfirmState.UNCONFIRMED, "Relay has no one last value of lock.front")

    async def away(entity: str) -> list[dict[str, Any]]:
        raise ConnectionError

    monkeypatch.setattr(house.bus, "state", away)
    c = await house.ask()
    assert await house.svc.confirm(now() + LATER) == []  # it may be back in a moment, with what happened in time
    await house.svc.confirm(now() + LATER + PATIENCE)
    assert house.now(c) == (ConfirmState.UNCONFIRMED, "Relay did not answer")


async def test_the_policy_can_name_a_better_witness_give_it_longer_or_ask_for_none() -> None:
    house = House(confirm={"component": "bolt", "value": "thrown", "within": "2m"})
    assert (await house.svc.preview("ent_DOOR", "lock.lock"))["expected"] == {"component": "bolt", "value": "thrown", "ref": None,
                                                                               "attributes": None, "tolerance": None,
                                                                               "entity": None, "signal": None}
    c = await house.ask()
    house.say("locked")
    assert await house.svc.confirm(now() + LATER) == []
    house.say("thrown", component="bolt", ref="binary_sensor.bolt")
    assert await house.svc.confirm(now() + LATER) == [c.id] and house.now(c)[0] is ConfirmState.CONFIRMED
    assert (await House(confirm=False).ask()).confirmation is None
    assert (await house.svc.preview("ent_DOOR", "lock.open"))["expected"]["component"] == "bolt"
    assert (await House().ask("lock.open")).confirmation is None  # the adapter doesn't know what that leaves
    with pytest.raises(ValidationError, match="in quotes"):
        Confirm.model_validate({"component": "power", "value": True})
    with pytest.raises(ValidationError, match="together"):
        Confirm.model_validate({"value": "on"})


async def test_a_light_told_to_turn_on_at_no_brightness_is_off() -> None:
    ha = HomeAssistantAdapter("lake", "http://ha", "t", {"e": "light.x"})
    for params, value in (({}, "on"), ({"brightness_pct": 40}, "on"), ({"brightness_pct": 0}, "off")):
        c = Command(id="c", target="e", action="light.turn_on", params=params, requested_by="t", created=now(), updated=now())
        assert (await ha.dry_run(c))["expected"] == {"ref": "light.x", "value": value}


async def test_a_restart_goes_on_watching_and_running_alone_does_not_start() -> None:
    db = Database("memory")
    c = await House(db).ask()
    after = House(db)
    after.n = 5
    after.say("locked")
    assert await after.svc.confirm() == [c.id] and after.now(c)[0] is ConfirmState.CONFIRMED
    alone = House()
    alone.bus.last = None  # no Relay, so nothing to see it with
    assert (await alone.ask()).confirmation is None


async def test_an_old_report_that_arrives_late_is_not_proof() -> None:
    """Someone locked the door, someone unlocked it, and the link brings the first of those after the lock jammed."""
    house = House()
    c = await house.ask()
    house.say("locked", ago=300)
    assert await house.svc.confirm() == []
    assert await house.svc.confirm(now() + LATER) == [c.id]
    assert house.now(c) == (ConfirmState.UNCONFIRMED, "lock.front became locked 300 s before the command by its own clock: "
                            "an old report that came late, or a clock that is behind")


async def test_the_same_reading_sent_again_is_not_proof() -> None:
    house = House(lock="locked")
    at = house.bus.last["ent_DOOR"][0]["components"]["lock"]["time"]  # type: ignore[index]
    c = await house.ask()
    house.say("locked")
    house.bus.last["ent_DOOR"][0]["components"]["lock"]["time"] = at  # type: ignore[index]
    assert await house.svc.confirm() == []
    await house.svc.confirm(now() + LATER)
    assert house.now(c) == (ConfirmState.CONFIRMED, "it was already so")


async def test_what_happened_long_after_a_command_says_nothing_about_it() -> None:
    """Helm was down for an hour, and meanwhile someone locked the door by hand, or unlocked it again."""
    for value in ("locked", "unlocked"):
        house = House()
        c = await house.ask()
        house.say(value, ago=-3600)
        await house.svc.confirm(now() + timedelta(hours=2))
        assert house.now(c) == (ConfirmState.UNCONFIRMED, "Helm couldn't look in time, and lock.front has changed since")
    house = House()
    c = await house.ask()
    house.say("locked", ago=-10)  # in time, though Helm looks late
    await house.svc.confirm(now() + timedelta(hours=2))
    assert house.now(c) == (ConfirmState.CONFIRMED, None)


async def test_after_a_long_restart_relay_gets_its_time_to_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Helm was down for two hours and looks before it is connected (#39)."""
    house = House()
    c = await house.ask()
    house.say("locked", ago=-10)
    answer, back = house.bus.state, now() + timedelta(hours=2)

    async def away(entity: str) -> list[dict[str, Any]]:
        raise ConnectionError

    monkeypatch.setattr(house.bus, "state", away)
    assert await house.svc.confirm(back) == [] == await house.svc.confirm(back + timedelta(minutes=4))
    monkeypatch.setattr(house.bus, "state", answer)
    assert await house.svc.confirm(back + timedelta(minutes=4, seconds=1)) == [c.id]
    assert house.now(c) == (ConfirmState.CONFIRMED, None)


async def test_an_old_state_said_again_is_not_proof() -> None:
    """The bridge reads the door again before the unlock shows, and then the lock jams (#39)."""
    house = House()
    house.say("locked", ago=600, changed=600)
    c = await house.ask("lock.unlock")
    jam = await house.ask()
    house.say("locked", changed=600)
    assert await house.svc.confirm() == []
    house.say("jammed", changed=0)
    await house.svc.confirm(now() + LATER)
    assert house.now(jam) == (ConfirmState.UNCONFIRMED, "lock.front is jammed, not locked")
    assert house.now(c)[0] is ConfirmState.UNCONFIRMED
    ok = await house.ask()
    house.say("locked", changed=0)
    assert await house.svc.confirm() == [ok.id]


@pytest.mark.parametrize("ahead", [-90, -20, 20, 90])
async def test_a_sites_clock_that_differs_is_reckoned_with(ahead: float) -> None:
    house = House(ahead=ahead)
    c = await house.ask()
    assert abs((c.result or {})["clock_s"] - ahead) <= 1
    house.say("locked", ago=60)  # someone did that a minute ago, and it comes late
    assert await house.svc.confirm() == []
    house.say("locked")
    assert await house.svc.confirm() == [c.id] and house.now(c) == (ConfirmState.CONFIRMED, None)
    late = await house.ask("lock.unlock")
    house.say("unlocked", ago=-60)
    await house.svc.confirm(now() + timedelta(hours=1))
    assert "changed since" in str(house.now(late)[1])


@pytest.mark.parametrize("ahead", [-90, 90])
async def test_a_witness_goes_by_its_own_clock(ahead: float) -> None:
    """The policy can name one that another system watches, whose clock is right."""
    for source, ref in (("plc", "bolt7"), ("home-assistant", "binary_sensor.bolt")):
        house = House(ahead=ahead, confirm={"component": "bolt", "value": "thrown"})
        house.say("open", component="bolt", ref=ref, source=source, ago=600)
        c = await house.ask()
        house.say("thrown", component="bolt", ref=ref, source=source, ago=60)  # from before the command
        assert await house.svc.confirm() == []
        house.say("thrown", component="bolt", ref=ref, source=source)
        assert await house.svc.confirm() == [c.id] and house.now(c) == (ConfirmState.CONFIRMED, None), source


async def test_a_clock_nobody_told_helm_about_is_said_and_proves_nothing() -> None:
    house = House()  # its answer has no time in it
    house.ahead = 40
    c = await house.ask()
    house.say("locked", ago=20)  # from before the command, and it looks like after
    assert await house.svc.confirm() == [] == await house.svc.confirm(now() + timedelta(seconds=25))
    await house.svc.confirm(now() + LATER)
    state, why = house.now(c)
    assert state is ConfirmState.UNCONFIRMED and why == "lock.front is locked, but its clock is ahead of Helm's by 20 s or more"
    house.ahead = -40
    house.say("unlocked", ago=60)
    c = await house.ask()
    house.say("locked")
    await house.svc.confirm(now() + LATER)
    assert "40 s before the command by its own clock" in str(house.now(c)[1])


async def test_a_clock_a_little_off_is_not_worth_a_word() -> None:
    assert "clock_s" not in ((await House(ahead=2).ask()).result or {})
    assert "clock_s" not in ((await House().ask()).result or {})


@pytest.mark.parametrize("odd", ["a while ago", None, 7, "2026-12-20T10:00:00"])
async def test_a_time_that_cant_be_read_stops_nothing_else(odd: Any) -> None:
    house = House()
    house.svc.adapters["house"].entities["ent_GATE"] = "lock.gate"  # type: ignore[attr-defined]
    last = house.bus.last
    assert last is not None
    gate = {"value": "locked", "quality": "good", "ref": "lock.gate", "time": odd}
    last["ent_GATE"] = [{"site": "lake", "entity": "ent_GATE", "components": {"lock": gate}, "stale": {}}]
    bad = await house.svc.request("ent_GATE", "lock.unlock", requested_by="adam")
    gate["value"] = "unlocked"
    good = await house.ask()
    house.say("locked")
    house.bus.last["ent_GATE"] = last["ent_GATE"]  # type: ignore[index]
    assert bad.state is CommandState.SUCCEEDED
    assert await house.svc.confirm() == [good.id]
    assert await house.svc.confirm(now() + LATER) == [bad.id]
    assert house.now(bad)[0] is ConfirmState.UNCONFIRMED


async def test_an_answer_that_makes_no_sense_is_no_answer() -> None:
    house = House()
    c = await house.ask()
    house.bus.last = {"ent_DOOR": [{"site": "lake"}]}
    assert await house.svc.confirm(now() + LATER) == []
    await house.svc.confirm(now() + LATER + PATIENCE)
    assert house.now(c) == (ConfirmState.UNCONFIRMED, "Relay did not answer")


async def test_two_helms_on_one_database_settle_a_command_once() -> None:
    db = Database("memory")
    house = House(db)
    other = House(db)
    c = await house.ask()
    for h in (house, other):
        h.say("locked")
    assert [await house.svc.confirm(), await other.svc.confirm()] == [[c.id], []]
    assert [e["event"] for e in house.svc.audit.entries(c.id)].count("confirmed") == 1


async def test_the_watcher_confirms_and_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("helm.service.EVERY", 0.01)
    house = House()
    await house.svc.start()
    c = await house.ask()
    house.say("locked")
    for _ in range(200):
        await asyncio.sleep(0.01)
        if house.now(c)[0] is ConfirmState.CONFIRMED:
            break
    await asyncio.wait_for(house.svc.stop(), 5)
    assert house.now(c)[0] is ConfirmState.CONFIRMED


def test_numbers_as_text_are_the_numbers() -> None:
    assert same("40.0", 40) and same("on", "on") and not same("on", "off") and not same("1", True) and not same(None, 0)
    assert same("39.8", 40, 0.5) and same("40.1", 40, 0.1) and not same("39.4", 40, 0.5) and not same("off", 40, 0.5)


def choke(**confirm: Any) -> House:
    how = {"component": "position", "param": "percent"} | confirm
    house = House(limits={"percent": {"min": 0, "max": 100, "required": True}}, confirm=how)
    house.say("20.1", component="position", ref="sensor.choke", ago=60)
    return house


@pytest.mark.parametrize(("reads", "tolerance", "why"), [
    ("39.8", 0.5, None), ("40.0", None, None), ("39.8", None, "position is 39.8, not 40"), ("38", 0.5, "give or take 0.5"),
])  # fmt: skip
async def test_a_value_near_enough_to_what_was_asked_confirms(reads: str, tolerance: float | None, why: str | None) -> None:
    house = choke(tolerance=tolerance)
    c = await house.ask("lock.set", percent=40)
    assert c.expected and (c.expected.value, c.expected.tolerance) == (40, tolerance)
    house.say(reads, component="position", ref="sensor.choke")
    if why is None:
        assert await house.svc.confirm() == [c.id] and house.now(c) == (ConfirmState.CONFIRMED, None)
        return
    assert await house.svc.confirm() == []
    assert await house.svc.confirm(now() + LATER) == [c.id]
    state, said = house.now(c)
    assert state is ConfirmState.UNCONFIRMED and said and why in said


async def test_a_reading_that_wavers_near_what_was_asked_is_no_proof_it_moved() -> None:
    house = choke(tolerance=1)
    c = await house.ask("lock.set", percent=21)
    house.say("20.2", component="position", ref="sensor.choke")
    assert await house.svc.confirm() == [] and house.now(c)[0] is ConfirmState.WAITING
    assert await house.svc.confirm(now() + LATER) == [c.id] and house.now(c) == (ConfirmState.CONFIRMED, "it was already so")


@pytest.mark.parametrize(("limits", "confirm", "why"), [
    ({}, {"param": "percent"}, "required: true"), ({"percent": {}}, {"param": "percent"}, "required: true"),
    ({}, {"value": "on", "tolerance": 1}, "for a number"), ({}, {"value": 1, "param": "percent"}, "not both"),
    ({}, {"value": 1, "tolerance": 0}, "greater than 0"),
])  # fmt: skip
def test_a_policy_that_could_never_confirm_is_refused(limits: dict[str, Any], confirm: dict[str, Any], why: str) -> None:
    with pytest.raises(ValidationError, match=why):
        Policy.model_validate({"name": "chokes", "limits": limits, "confirm": {"component": "position"} | confirm})
