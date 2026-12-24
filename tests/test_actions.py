"""What can be asked of one target (relay#33)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from helm.app import create_app
from helm.bus import MemoryBus
from helm.db import Database
from helm.service import HelmService

from .conftest import config


def helm() -> HelmService:
    return HelmService(
        config(
            adapters={"house": {"type": "log"}, "ha": {"type": "homeassistant", "url": "http://ha", "token": "t",
                      "entities": {"ent_LAMP": "light.dock", "ent_DOOR": "lock.front", "ent_FAN": "fan.attic"}}},
            routes=[{"adapter": "house", "match": {"action": "valve.*"}}, {"adapter": "ha"}],
            policies=[{"name": "lights", "match": {"action": "light.*"}, "approvals": 1, "approvers": ["owners"],
                       "own_approval": ["ent_LAMP"]},
                      {"name": "shut", "match": {"action": "lock.lock"}, "interlocks": [{"type": "lockout", "reason": "away"}]}],
        ),
        Database("memory"), MemoryBus("helm", "lake"),
    )  # fmt: skip


async def test_a_light_can_be_switched_and_says_what_it_takes() -> None:
    svc = helm()
    before = len(svc.audit.entries())
    on, off = await svc.actions("ent_LAMP", "adam")
    assert (on["action"], off["action"]) == ("light.turn_on", "light.turn_off")
    assert on["allowed"] and on["approvals_needed"] == 1 and on["own_approval"] and on["policy"] == "lights"
    assert (on["expected"]["value"], off["expected"]["value"]) == ("on", "off")
    assert len(svc.audit.entries()) == before and svc.commands() == []


async def test_own_approval_is_answered_for_whoever_asks() -> None:
    svc = helm()
    for by, roles, own in [("adam", None, True), ("cal", None, False), ("", None, False), ("agent:seer", ["owners"], False),
                           ("dee", ["owners"], True), ("adam", [], False)]:  # fmt: skip
        assert (await svc.actions("ent_LAMP", by, roles))[0]["own_approval"] is own, (by, roles)
    assert "http://ha" not in str(await svc.actions("ent_LAMP", "adam"))  # nothing about how the house is reached


async def test_only_what_a_policy_covers_is_offered_and_why_it_would_be_stopped() -> None:
    svc = helm()
    [lock] = await svc.actions("ent_DOOR")  # no policy allows unlocking
    assert lock["action"] == "lock.lock" and not lock["allowed"] and lock["reasons"] == ["away"]
    assert await svc.actions("ent_FAN") == [] == await svc.actions("ent_SOFA")
    await svc.hold("cal", target="ent_LAMP", reason="wet paint")
    assert (await svc.actions("ent_LAMP"))[0]["reasons"] == ["ent_LAMP is on hold by cal: wet paint"]


def test_over_http() -> None:
    svc = helm()
    c = TestClient(create_app(svc.cfg, svc, start=False))
    assert [a["action"] for a in c.get("/actions", params={"target": "ent_LAMP"}).json()] == ["light.turn_on", "light.turn_off"]
    assert c.get("/actions").status_code == 422
    said = {by: c.get("/actions", params={"target": "ent_LAMP"} | by_).json()[0]["own_approval"]
            for by, by_ in {"adam": {"by": "adam"}, "cal": {"by": "cal"}, "nobody": {}}.items()}  # fmt: skip
    assert said == {"adam": True, "cal": False, "nobody": False}
