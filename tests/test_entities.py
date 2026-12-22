"""The Home Assistant adapter finds a target's entity in Lattice, so a new device needs no change to Helm's file (#23)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from helm.adapters import HomeAssistantAdapter, LogAdapter
from helm.bus import MemoryBus
from helm.db import Database
from helm.models import Command, CommandState
from helm.reach import LatticeConfig, LatticeNames
from helm.service import HelmService

from .conftest import config


class House:
    """A Lattice with a few things in it, and the Home Assistant of the lake house."""

    def __init__(self) -> None:
        self.names: dict[str, list[list[str]]] = {
            "lt-porch": [["ha_entity", "lake/light.porch"], ["mac", "aa:bb"]],
            "lt-door": [["ha_entity", "lake/lock.front_door"]],
            "lt-barn": [["ha_entity", "hewie/light.barn"]],
            "lt-two": [["ha_entity", "lake/light.a"], ["ha_entity", "lake/light.b"]],
            "lt-all": [["ha_entity", "lake/all"]],
            "lt-list": [["ha_entity", "lake/light.a,lock.b"]],
            "lt-pump": [["ha_entity", "lake/switch.pump"]],
            "lt-pump-device": [["ha_entity", "lake/switch.pump"]],
            "lt-pipe": [["tag", "PT-101"]],
        }
        self.merged = {"lt-old": "lt-porch"}
        self.up = True
        self.sent: list[dict[str, Any]] = []

    def lattice(self, req: httpx.Request) -> httpx.Response:
        if not self.up:
            raise httpx.ConnectError("refused")
        asked = req.url.path.removeprefix("/api/ns/home/entities/")
        if req.url.path == "/api/ns/home/lookup":
            scheme, _, value = req.url.params["ref"].partition("=")
            return httpx.Response(200, json={"entities": [e for e, ids in self.names.items() if [scheme, value] in ids]})
        eid = self.merged.get(asked, asked)
        if eid not in self.names:
            return httpx.Response(404, json={"error": f"no entity {asked}"})
        return httpx.Response(200, json={"id": eid, "members": [{"identifiers": [i]} for i in self.names[eid]]})

    def ha(self, req: httpx.Request) -> httpx.Response:
        self.sent.append({"path": req.url.path, **json.loads(req.content)})
        return httpx.Response(200, json=[])


@pytest.fixture
def house() -> House:
    return House()


@pytest.fixture
def svc(house: House) -> HelmService:
    names = LatticeNames(LatticeConfig(url="http://lattice", namespace="home"), httpx.MockTransport(house.lattice))
    ha = HomeAssistantAdapter("lake-ha", "http://ha", "t", {"lt-lamp": "light.lamp"}, site="lake", finder=names,
                              transport=httpx.MockTransport(house.ha))
    return HelmService(config(), Database("memory"), MemoryBus("helm", "lake"), adapters={"house": ha})


async def on(svc: HelmService, target: str) -> Command:
    return await svc.request(target, "light.turn_on", requested_by="adam")


async def test_a_new_device_works_as_soon_as_lattice_knows_it(svc: HelmService, house: House) -> None:
    assert (await on(svc, "lt-new")).state is CommandState.BLOCKED
    house.names["lt-new"] = [["ha_entity", "lake/light.new"]]
    assert (await svc.preview("lt-new", "light.turn_on"))["would"]["body"] == {"entity_id": "light.new"}
    done = await on(svc, "lt-new")
    assert done.state is CommandState.SUCCEEDED and done.acts_on == "light.new"
    assert house.sent == [{"path": "/api/services/light/turn_on", "entity_id": "light.new"}]
    steps = {r["event"]: r["detail"] for r in svc.audit.entries(done.id)}
    assert steps["requested"]["acts_on"] == steps["started"]["acts_on"] == "light.new"


@pytest.mark.parametrize(("target", "why"), [
    ("lt-nobody", "Lattice doesn't know it"),
    ("lt-barn", "Lattice has none for it at lake"),  # another house's: never this Home Assistant's light.barn
    ("lt-pipe", "Lattice has none for it at lake"),
    ("lt-two", "Lattice has light.a, light.b for it at lake"),
    ("lt-pump-device", "switch.pump is lt-pump and lt-pump-device in Lattice"),  # a policy may name only the other
    ("lt-old", "it is lt-porch in Lattice now, so ask for that"),
    ("lt-all", "isn't one entity id: 'all'"),
    ("lt-list", "isn't one entity id: 'light.a,lock.b'"),
    ("../entities/lt-porch", "Lattice doesn't know it"),
])
async def test_a_target_that_isnt_one_entity_of_this_house_is_refused(
    svc: HelmService, house: House, target: str, why: str
) -> None:
    got = await on(svc, target)
    assert got.state is CommandState.BLOCKED and why in got.reasons[0]
    assert house.sent == []


async def test_an_entity_in_the_map_has_only_that_target(svc: HelmService, house: House) -> None:
    house.names["lt-lamp-again"] = [["ha_entity", "lake/light.lamp"]]
    got = await on(svc, "lt-lamp-again")
    assert got.state is CommandState.BLOCKED and "light.lamp is lt-lamp in adapter 'lake-ha', so ask for that" in got.reasons[0]


async def test_a_command_that_waited_through_the_change_to_site_is_asked_for_again(svc: HelmService, house: House) -> None:
    asked = await svc.request("lt-door", "lock.unlock", requested_by="cal")
    asked.acts_on = None  # as a Helm from before kept it
    svc._save(asked)
    await svc.approve(asked.id, "adam")
    got = await svc.approve(asked.id, "bea")
    assert got.state is CommandState.FAILED and "ask again" in got.reasons[0] and house.sent == []


@pytest.mark.parametrize(("said", "kept"), [(None, None), ({}, None), ({"acts_on": 7}, "7"), ({"acts_on": "n1"}, "n1")])
async def test_what_a_plug_in_says_it_acts_on_is_kept_as_text(said: Any, kept: str | None) -> None:
    class PlugIn(LogAdapter):
        async def dry_run(self, cmd: Command) -> dict[str, Any]:
            return said  # type: ignore[no-any-return]

    svc = HelmService(config(), Database("memory"), MemoryBus("helm", "lake"), adapters={"house": PlugIn("house")})
    done = await on(svc, "lt-x")
    assert done.state is CommandState.SUCCEEDED and svc.get(done.id).acts_on == kept


async def test_the_map_in_the_file_wins_and_needs_no_lattice(svc: HelmService, house: House) -> None:
    house.up = False
    assert (await on(svc, "lt-lamp")).state is CommandState.SUCCEEDED
    got = await on(svc, "lt-porch")
    assert got.state is CommandState.BLOCKED and "Lattice did not answer (ConnectError)" in got.reasons[0]


async def test_an_approved_command_acts_on_what_was_asked_for_or_not_at_all(svc: HelmService, house: House) -> None:
    async def approved() -> Command:
        asked = await svc.request("lt-door", "lock.unlock", requested_by="cal")
        assert asked.acts_on == "lock.front_door"  # for whoever approves it to see
        await svc.approve(asked.id, "adam")
        return asked

    asked = await approved()
    assert (await svc.approve(asked.id, "bea")).state is CommandState.SUCCEEDED
    assert [s["entity_id"] for s in house.sent] == ["lock.front_door"]

    asked = await approved()
    house.names["lt-door"] = [["ha_entity", "lake/lock.gun_safe"]]
    got = await svc.approve(asked.id, "bea")
    assert got.state is CommandState.FAILED
    assert "was lock.front_door when this was asked for and is lock.gun_safe now, so ask again" in got.reasons[0]

    house.names["lt-door"] = [["ha_entity", "lake/lock.front_door"]]
    asked = await approved()
    house.up = False
    assert (await svc.approve(asked.id, "bea")).state is CommandState.FAILED
    assert len(house.sent) == 1


def test_a_site_needs_lattice_in_the_config() -> None:
    ha = {"type": "homeassistant", "url": "http://ha", "token": "t", "site": "lake"}
    with pytest.raises(ValueError, match="needs lattice in the config"):
        HelmService(config(adapters={"house": ha}), Database("memory"), MemoryBus("helm", "lake"))
    lattice = {"url": "http://lattice", "namespace": "home"}
    svc = HelmService(config(adapters={"house": ha}, lattice=lattice), Database("memory"), MemoryBus("helm", "lake"))
    adapter = svc.adapters["house"]
    assert isinstance(adapter, HomeAssistantAdapter) and isinstance(adapter.finder, LatticeNames)


async def test_without_a_site_only_the_map_counts() -> None:
    ha = HomeAssistantAdapter("lake-ha", "http://ha", "t", {}, finder=LatticeNames(LatticeConfig(url="http://x", namespace="h")))
    svc = HelmService(config(), Database("memory"), MemoryBus("helm", "lake"), adapters={"house": ha})
    assert "in adapter 'lake-ha'" in (await on(svc, "lt-porch")).reasons[0]
