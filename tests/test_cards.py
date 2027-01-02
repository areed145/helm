"""The cards about a thing (areed145/helm#111), in the shape of Relay's docs/reference/cards.md."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from helm.app import create_app
from helm.bus import MemoryBus
from helm.db import Database
from helm.service import HelmService

from .conftest import config


def cards(c: TestClient, entity: str, *inside: str) -> dict[str, dict[str, Any]]:
    got = c.get("/api/cards", params={"entity": entity, "inside": list(inside)})
    assert got.status_code == 200
    return {x["id"]: x for x in got.json()["cards"]}


def app() -> tuple[TestClient, HelmService]:
    svc = HelmService(config(), Database("memory"), MemoryBus("helm", "lake"))
    return TestClient(create_app(config(), svc, start=False)), svc


async def test_what_waits_comes_first_then_what_was() -> None:
    c, svc = app()
    await svc.request("ent_DOOR", "light.turn_on", {"brightness_pct": 40}, requested_by="kim", reason="dark")
    waits = await svc.request("ent_DOOR", "lock.unlock", {}, requested_by="kim", reason="plumber")
    got = cards(c, "ent_DOOR")
    assert [(x["title"], x["rank"]) for x in got.values()] == [
        ("Commands waiting for approval", "act"),
        ("Past commands", "reference"),
    ]
    [row] = got["waiting"]["rows"]
    assert row["text"] == "Unlock" and row["note"] == "waiting for approval, asked by kim, plumber"
    assert row["to"] == {"kind": "command", "id": waits["id"] if isinstance(waits, dict) else waits.id}
    [was] = got["past"]["rows"]
    assert was["text"] == "Turn on: brightness pct 40" and was["note"].startswith("done") and "tone" not in was


async def test_what_waits_and_is_on_hold_in_it_but_not_its_past() -> None:
    c, svc = app()
    await svc.request("ent_LAMP", "light.turn_on", {}, requested_by="kim", reason="dark")
    await svc.request("ent_DOOR", "lock.unlock", {}, requested_by="kim", reason="plumber")
    await svc.hold("cal", target="ent_LAMP", reason="on the ladder", for_work=True)
    got = cards(c, "ent_HALL", "ent_DOOR", "ent_LAMP")
    assert list(got) == ["waiting", "holds"]
    [hold] = got["holds"]["rows"]
    assert hold["text"] == "cal is working on it" and hold["note"] == "on the ladder"
    assert hold["to"] == {"kind": "entity", "id": "ent_LAMP"} and hold["tone"] == "warning"
    assert cards(c, "ent_PORCH") == {}


async def test_a_hold_on_everything_is_on_every_thing() -> None:
    c, svc = app()
    svc.hold_all("cal", "after the restore")
    assert cards(c, "ent_PORCH")["holds"]["rows"][0]["label"] == "Everything"


async def test_a_refused_one_says_why() -> None:
    c, svc = app()
    await svc.request("ent_V", "valve.open", {}, requested_by="kim", reason="flow")
    [row] = cards(c, "ent_V")["past"]["rows"]
    assert row["note"].startswith("not allowed: ") and "plant in maintenance" in row["note"] and row["tone"] == "warning"
