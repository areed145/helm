"""A command is confirmed when the world shows it took effect, and not before (relay#56)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from helm.adapters import HomeAssistantAdapter
from helm.bus import MemoryBus
from helm.db import Database, now
from helm.models import Command, ConfirmState
from helm.policy import Confirm
from helm.service import HelmService

from .conftest import config

LATER = timedelta(seconds=31)


class House:
    """A pretend Home Assistant and the last values Relay has of it: a lock that turns, or jams."""

    def __init__(self, db: Database | None = None, lock: str = "unlocked", **policy: Any) -> None:
        self.bus = MemoryBus("helm", "lake")
        self.n, self.sent = 0, 0
        self.say(lock)

        def turn(req: httpx.Request) -> httpx.Response:
            self.sent += 1
            return httpx.Response(200, json=[])

        ha = HomeAssistantAdapter("lake", "http://ha", "t", {"ent_DOOR": "lock.front"}, transport=httpx.MockTransport(turn))
        cfg = config(policies=[{"name": "locks", "match": {"action": "lock.*"}, **policy}])
        self.svc = HelmService(cfg, db or Database("memory"), self.bus, adapters={"house": ha})

    def say(self, value: str, quality: str = "good", component: str = "lock", ref: str = "lock.front") -> None:
        self.n += 1
        shown = {"value": value, "quality": quality, "ref": ref, "time": "t", "message": f"m{self.n}"}
        had = (self.bus.last or {}).get("ent_DOOR") or [{"site": "lake", "entity": "ent_DOOR", "components": {}, "stale": {}}]
        had[0]["components"][component] = shown
        self.bus.last = {"ent_DOOR": had}

    async def ask(self, action: str = "lock.lock") -> Command:
        return await self.svc.request("ent_DOOR", action, requested_by="adam")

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
    house.say("locked", quality)
    c = await house.ask()
    await house.svc.confirm(now() + LATER)
    assert house.now(c) == (ConfirmState.UNCONFIRMED, f"lock.front was locked before, and its last value is {quality}")


async def test_not_hearing_is_not_confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    house = House()
    house.bus.last = {}
    c = await house.ask()
    await house.svc.confirm(now() + LATER)
    assert house.now(c) == (ConfirmState.UNCONFIRMED, "Relay has no last value of lock.front")

    async def away(entity: str) -> list[dict[str, Any]]:
        raise ConnectionError

    monkeypatch.setattr(house.bus, "state", away)
    c = await house.ask()
    assert await house.svc.confirm() == []
    await house.svc.confirm(now() + LATER)
    assert house.now(c) == (ConfirmState.UNCONFIRMED, "Relay did not answer")


async def test_the_policy_can_name_a_better_witness_give_it_longer_or_ask_for_none() -> None:
    house = House(confirm={"component": "bolt", "value": "thrown", "within": "2m"})
    assert (await house.svc.preview("ent_DOOR", "lock.lock"))["expected"] == {"component": "bolt", "value": "thrown", "ref": None}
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
