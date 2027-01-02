"""A second person before an important policy is loosened (areed145/relay#748)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from relay import Envelope

from helm.app import create_app
from helm.bus import own_registry
from helm.db import now
from helm.second_person import Asked, WaitingChange, loosens
from helm.service import CommandError, HelmService
from helm.setups import Setup, SetupError

from .test_setups import bare, node

GAS: dict[str, Any] = {
    "name": "gas", "match": {"action": "valve.*"}, "approvals": 2, "approvers": ["owner"], "max_per_hour": 2,
    "limits": {"percent": {"min": 0, "max": 50, "required": True}},
    "interlocks": [{"type": "window", "start": "07:00", "end": "19:00"}],
}  # fmt: skip
LIGHTS: dict[str, Any] = {"name": "lights", "match": {"action": "light.*"}}
PAD: dict[str, Any] = {
    "policies": [GAS, LIGHTS], "roles": {"adam": ["owner"], "sam": ["owner", "boss"]},
    "routes": [{"match": {"action": "valve.*"}, "adapter": "house"}], "second_person": {"policies": ["gas*"], "role": "boss"},
}  # fmt: skip


def with_gas(**kw: Any) -> dict[str, Any]:
    return PAD | {"policies": [GAS | kw, LIGHTS]}


def put(svc: HelmService, body: dict[str, Any], by: str = "adam", **kw: Any) -> Any:
    return svc.set_up("pad", Setup.model_validate(body), by, **kw)


def asked(svc: HelmService, body: dict[str, Any], by: str = "adam", **kw: Any) -> WaitingChange:
    with pytest.raises(Asked) as e:
        put(svc, body, by, **kw)
    return e.value.waiting


def ready(**kw: Any) -> HelmService:
    svc = node(bare(**kw))
    put(svc, PAD)
    return svc


async def test_a_looser_policy_waits_and_the_old_one_holds() -> None:
    svc = ready()
    w = asked(svc, with_gas(approvals=1), why="Short of people")
    assert (w.by, w.needs, w.role, w.does) == ("adam", 1, "boss", ["'gas' takes 1 approvals, not 2"])
    assert svc.in_force()[0].approvals == 2 and w.title == "Change pad's setup: 'gas' takes 1 approvals, not 2"
    with pytest.raises(CommandError, match="isn't"):
        svc.agree(w.id, "kim")
    with pytest.raises(CommandError, match="only a person"):
        svc.agree(w.id, "agent:seer")
    assert svc.agree(w.id, "sam").needs == 0
    assert svc.in_force()[0].approvals == 1 and svc.waiting_changes() == []
    audit = [r["event"] for r in svc.audit.entries("setup:pad")]
    assert audit == ["setup_changed", "change_asked", "change_agreed", "setup_changed", "setup_agreed"]
    assert svc.audit.verify()["ok"]
    await svc.outbox.flush()
    sent: list[Envelope] = svc.bus.published  # type: ignore[attr-defined]
    for e in sent:
        own_registry().check(e)
    assert [e.kind for e in sent][1:] == ["control.setup_change.asked", "control.setup_change.agreed", "control.setup.changed"]
    assert sent[-1].data["agreed_by"] == ["sam"]


@pytest.mark.parametrize(
    "body",
    [
        with_gas(approvals=1),
        with_gas(approvers=[]),
        with_gas(approvers=["owner", "ops"]),
        with_gas(own_approval=["ent_V"]),
        with_gas(limits={"percent": {"min": 0, "max": 60, "required": True}}),
        with_gas(limits={"percent": {"min": 0, "max": 50}}),
        with_gas(limits=GAS["limits"] | {"force": {}}),
        with_gas(interlocks=[]),
        with_gas(max_per_hour=None),
        with_gas(expires="5h"),
        with_gas(confirm=False),
        with_gas(match={"action": "valve.open"}),
        PAD | {"policies": [LIGHTS]},
        PAD | {"policies": [LIGHTS | {"name": "first", "match": {"action": "*"}}, GAS, LIGHTS]},
        PAD | {"roles": PAD["roles"] | {"kim": ["owner"]}},
        PAD | {"roles": {"adam": ["owner", "boss"], "sam": ["owner", "boss"]}},
        {k: v for k, v in PAD.items() if k != "second_person"},
        PAD | {"second_person": {"policies": ["gas*"]}},
        PAD | {"exercise": True, "namespace": "toy"},
        PAD | {"namespace": "other"},
        PAD | {"place": "site=void"},
        PAD | {"hierarchy": "location"},
        PAD | {"roles": PAD["roles"] | {"kim": ["owner@pad"]}},
        with_gas(limits={"percent": {"min": "nan", "max": "nan", "required": True}}),
    ],
)
def test_what_waits(body: dict[str, Any]) -> None:
    assert loosens(PAD, body, "pad") and loosens(PAD, None, "pad")
    assert loosens({k: v for k, v in PAD.items() if k != "second_person"}, body, "pad") == []


@pytest.mark.parametrize(
    "body",
    [
        PAD,
        with_gas(approvals=3, max_per_hour=1, expires="10m", limits={"percent": {"min": 5, "max": 40, "required": True}}),
        with_gas(interlocks=[*GAS["interlocks"], {"type": "lockout"}]),
        PAD | {"policies": [GAS, LIGHTS | {"match": {"action": "*"}}]},
        PAD | {"roles": {"sam": ["owner", "boss"], "kim": ["guest"]}},
        PAD | {"second_person": {"policies": ["gas*", "lights"], "role": "boss"}},
    ],
)
def test_what_is_done_at_once(body: dict[str, Any]) -> None:
    assert loosens(PAD, body, "pad") == []


def test_what_a_service_asks_for_takes_two_people_and_sending_it_again_keeps_the_yes() -> None:
    svc = ready(roles={"jo": ["boss"]})
    w = asked(svc, with_gas(approvals=1), "service:onboard")
    assert w.needs == 2 and svc.agree(w.id, "sam").needs == 1
    assert asked(svc, with_gas(approvals=1), "service:onboard").agreed == ["sam"]
    with pytest.raises(CommandError, match="already"):
        svc.agree(w.id, "sam")
    with pytest.raises(CommandError, match="answer that one first"):
        put(svc, with_gas(approvals=1), "adam")
    svc.agree(w.id, "jo")
    assert svc.in_force()[0].approvals == 1


def test_it_is_turned_down_taken_back_or_lapses() -> None:
    svc = ready()
    w = asked(svc, with_gas(approvals=1))
    with pytest.raises(CommandError, match="say why"):
        svc.turn_down(w.id, "sam")
    svc.turn_down(w.id, "sam", "Not now")
    svc.turn_down(asked(svc, with_gas(approvals=1)).id, "adam")
    w = asked(svc, with_gas(approvals=1))
    svc.lapse(now() + timedelta(hours=25))
    with pytest.raises(LookupError):
        svc.agree(w.id, "sam")
    events = [r["event"] for r in svc.audit.entries("setup:pad") if r["event"] != "change_asked"]
    assert events == ["setup_changed", "change_turned_down", "change_withdrawn", "change_lapsed"]


def test_it_never_undoes_what_was_changed_since() -> None:
    svc = ready()
    w = asked(svc, with_gas(approvals=1))
    put(svc, with_gas(approvals=3))
    with pytest.raises(CommandError, match="ask again"):
        svc.agree(w.id, "sam")
    assert svc.in_force()[0].approvals == 3 and len(svc.waiting_changes()) == 1


def test_no_other_site_takes_its_place() -> None:
    svc = ready()
    loose = {"policies": [GAS | {"name": "loose", "approvals": 0}]}
    for more in ({"place": "site=pad"}, {"hierarchy": "location", "namespace": "field"}):
        if "namespace" in more:
            svc = node(bare())
            put(svc, PAD | {"namespace": "field"})
        with pytest.raises(SetupError, match="take two people"):
            svc.set_up("zed", Setup.model_validate(loose | more), "adam")
    svc.set_up("zed", Setup.model_validate(loose), "adam")


def test_nobody_hands_out_the_roles_of_the_nodes_file_or_says_who_agrees() -> None:
    cfg = bare(policies=[GAS | {"name": "shut-in"}], second_person={"policies": ["shut-in", "lights"], "role": "boss"})
    svc = node(cfg)
    for role in ("owner", "boss@pad"):
        assert asked(svc, {"roles": {"kim": [role]}}).role == "boss"
    body = {"policies": [LIGHTS | {"approvals": 1}], "second_person": {"policies": ["zzz"], "role": "guest"}}
    put(svc, body | {"roles": {"kim": ["guest"]}})
    assert asked(svc, body | {"policies": [LIGHTS], "roles": {"kim": ["guest"]}}).role == "boss"


def test_an_exercise_or_a_first_setup_is_no_way_around_the_nodes_file() -> None:
    shut_in = GAS | {"name": "shut-in", "match": {"action": "valve.*", "site": "pad"}}
    svc = node(bare(policies=[shut_in], second_person={"policies": ["shut-in"], "role": "boss"}))
    toy = {"exercise": True, "namespace": "toy", "roles": {"kim": ["owner"]}}
    svc.setups.put("pad", Setup.model_validate(toy), "adam")  # from before the file had a list
    w = asked(svc, {"roles": {"kim": ["owner"]}})
    assert "kim gets the role owner" in w.does and w.role == "boss"
    svc.turn_down(w.id, "adam")
    svc.setups.remove("pad")
    assert "somewhere else" in asked(svc, {"place": "site=void"}).title
    assert "an exercise" in asked(svc, toy).title
    put(svc, {"place": "site=pad"})  # where it is anyway
    svc.take_down("pad", "adam")
    with pytest.raises(SetupError, match="take two people"):  # before pad has a setup too
        svc.set_up("zed", Setup.model_validate({"place": "site=pad"}), "adam")
    svc.set_up("zed", Setup.model_validate({"place": "site=zed9"}), "adam")


def test_a_site_says_who_agrees_when_the_file_doesnt() -> None:
    svc = ready(second_person={"policies": ["zzz"]})
    assert asked(svc, with_gas(approvals=1)).role == "boss"


def test_it_can_be_asked_again_after_another_change() -> None:
    svc = ready()
    old = asked(svc, with_gas(approvals=1))
    put(svc, PAD | {"policies": [GAS, LIGHTS | {"approvals": 1}]})
    new = asked(svc, with_gas(approvals=1))
    assert new.id != old.id
    svc.agree(new.id, "sam")
    assert [r["event"] for r in svc.audit.entries("setup:pad")].count("change_withdrawn") == 1


def test_taking_a_site_down_waits_and_the_file_lists_too() -> None:
    svc = ready(second_person={"policies": ["lights"], "role": "head"}, roles={"jo": ["head"]})
    with pytest.raises(Asked) as e:
        svc.take_down("pad", "adam", why="Closed")
    svc.agree(e.value.waiting.id, "jo")
    assert svc.setups.rows() == []
    plain = node(bare(second_person={"policies": ["lights"]}))
    body = {"policies": [LIGHTS | {"approvals": 1}]}
    put(plain, body)
    assert asked(plain, {"policies": [LIGHTS]}).role is None
    assert put(plain, {"policies": [LIGHTS]}, dry_run=True).warnings[-1].startswith("it takes two people")


def test_over_http() -> None:
    keys: list[Any] = [{"name": n, "token": n} for n in ("adam", "sam", "jo")]
    keys.append({"name": "service:onboard", "token": "t", "may": ["setup"]})
    cfg = bare(http={"callers": keys}, roles={"jo": ["boss"]})
    with TestClient(create_app(cfg, node(cfg), start=False)) as c:
        def key(n: str) -> dict[str, str]:
            return {"Authorization": f"Bearer {n}"}

        assert c.put("/api/setups/pad", json=PAD, headers=key("t")).status_code == 200
        got = c.put("/api/setups/pad?why=Short", json=with_gas(approvals=1), headers=key("t"))
        assert got.status_code == 202 and got.json()["asked"] and "2 more people" in got.json()["says"]
        [w] = c.get("/waiting-changes", headers=key("adam")).json()
        at = f"/waiting-changes/{w['id']}"
        assert c.post(f"{at}/agree", json={}, headers=key("t")).status_code == 403
        assert c.post(f"{at}/agree", json={}, headers=key("adam")).status_code == 409
        assert c.post(f"{at}/agree", json={"by": "jo"}, headers=key("sam")).status_code == 403
        assert c.post(f"{at}/agree", json={}, headers=key("sam")).json()["made"] is False
        assert c.post(f"{at}/agree", json={}, headers=key("jo")).json()["made"] is True
        assert c.get("/api/policies", headers=key("jo")).json()[0]["approvals"] == 1
        assert c.post(f"{at}/turn-down", json={"why": "x"}, headers=key("sam")).status_code == 404
        assert c.delete("/api/setups/pad", headers=key("t")).status_code == 202
