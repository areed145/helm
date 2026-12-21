"""Entity mapping: from a Lattice id to the equipment's own name, by hand or by asking Lattice."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from helm.adapters import AdapterError, HomeAssistantAdapter
from helm.entities import EntityError, LatticeMap, StaticMap, entity_map

from .test_adapters import cmd

ENTITIES: dict[str, dict[str, Any]] = {
    "lt-officelight": {"id": "lt-officelight", "members": [
        {"source": "ha-lake", "key": "light.office", "identifiers": {"ha_entity": "light.office"}},
        {"source": "hue", "key": "7", "identifiers": {"hue_id": "7"}}]},
    "lt-frontlock": {"id": "lt-frontlock", "members": [
        {"source": "ha-lake", "key": "lock.front_door", "identifiers": {"ha_entity": ["lock.front_door"]}}]},
    "lt-twonames": {"id": "lt-twonames", "members": [
        {"source": "ha-lake", "key": "light.a", "identifiers": {"ha_entity": "light.a"}},
        {"source": "ha-home", "key": "light.b", "identifiers": {"ha_entity": "light.b"}}]},
    "lt-nohaname": {"id": "lt-nohaname", "members": [{"source": "hue", "key": "8", "identifiers": {"hue_id": "8"}}]},
}


class FakeLattice:
    def __init__(self) -> None:
        self.up = True
        self.seen: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.seen.append(req)
        if not self.up:
            raise httpx.ConnectError("down", request=req)
        eid = req.url.path.rsplit("/", 1)[-1]
        if eid not in ENTITIES:
            return httpx.Response(404, json={"error": f"no entity {eid}"})
        return httpx.Response(200, json=ENTITIES[eid])


def lattice(fake: FakeLattice, **kw: Any) -> LatticeMap:
    opts: dict[str, Any] = {"scheme": "ha_entity", **kw}
    return LatticeMap("http://lattice:8095/", "home", token="lt-tok", transport=httpx.MockTransport(fake), **opts)


async def test_lattice_lookup() -> None:
    fake = FakeLattice()
    m = lattice(fake)
    assert await m("lt-officelight") == "light.office"
    assert await m("lt-frontlock") == "lock.front_door"
    assert fake.seen[0].url.path == "/api/ns/home/entities/lt-officelight"
    assert fake.seen[0].headers["authorization"] == "Bearer lt-tok"
    with pytest.raises(EntityError, match="more than one"):
        await m("lt-twonames")
    with pytest.raises(EntityError, match="no 'ha_entity' identifier"):
        await m("lt-nohaname")
    with pytest.raises(EntityError, match="no entity"):
        await m("lt-missing")


async def test_lattice_cache_and_outage() -> None:
    fake = FakeLattice()
    m = lattice(fake, ttl=0)
    assert await m("lt-officelight") == "light.office"
    fake.up = False
    assert await m("lt-officelight") == "light.office"  # an earlier answer stands in while Lattice is down
    with pytest.raises(EntityError, match="could not be reached"):
        await m("lt-frontlock")
    fake.up = True
    cached = lattice(fake)
    await cached("lt-frontlock")
    await cached("lt-frontlock")
    assert len([r for r in fake.seen if r.url.path.endswith("lt-frontlock")]) == 2  # one per map: the second was cached


async def test_lattice_by_source() -> None:
    m = LatticeMap("http://lattice", "home", source="hue", transport=httpx.MockTransport(FakeLattice()))
    assert await m("lt-officelight") == "7"
    with pytest.raises(ValueError, match="scheme"):
        LatticeMap("http://lattice", "home")


def test_entity_map_spec() -> None:
    assert isinstance(entity_map({"lt-a": "light.a"}), StaticMap)
    assert isinstance(entity_map({"map": {"lt-a": "light.a"}}), StaticMap)
    m = entity_map({"lattice": "http://lattice:8095", "namespace": "home", "scheme": "ha_entity", "ttl": 60})
    assert isinstance(m, LatticeMap) and m.base == "http://lattice:8095/api/ns/home" and m.ttl == 60


async def test_home_assistant_with_lattice() -> None:
    sent: list[dict[str, Any]] = []

    def ha(req: httpx.Request) -> httpx.Response:
        sent.append(json.loads(req.content))
        return httpx.Response(200, json=[])

    adapter = HomeAssistantAdapter("lake-ha", "http://ha:8123", "t", lattice(FakeLattice()),
                                   transport=httpx.MockTransport(ha))
    assert (await adapter.dry_run(cmd("lt-frontlock", "lock.lock")))["body"] == {"entity_id": "lock.front_door"}
    await adapter.execute(cmd("lt-officelight", "light.turn_on", brightness_pct=30))
    assert sent == [{"entity_id": "light.office", "brightness_pct": 30}]
    with pytest.raises(AdapterError, match="can't act on"):  # a wrong mapping can't unlock a light, or light a lock
        await adapter.dry_run(cmd("lt-officelight", "lock.unlock"))
    with pytest.raises(AdapterError, match="more than one"):
        await adapter.dry_run(cmd("lt-twonames", "light.turn_on"))
    assert (await adapter.dry_run(cmd("lt-officelight", "homeassistant.turn_off")))["body"]["entity_id"] == "light.office"
