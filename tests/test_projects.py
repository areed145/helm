"""Two projects on one node, each in its own namespace of Lattice (areed145/relay#452)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from textual.widgets import Static

from helm.app import create_app
from helm.bus import MemoryBus, own_registry
from helm.config import Config
from helm.console import Server
from helm.db import Database
from helm.service import CommandError, HelmService
from helm.setups import Setup, SetupError
from helm.tui import HelmConsole

from .conftest import calls

# what each namespace has: a thing, and what it is part of
LATTICE: dict[str, dict[str, list[str]]] = {
    "home": {"ent_LAMP": ["ent_LAKE"], "ent_LOOSE": [], "ent_TWICE": ["ent_LAKE"], "ent_LAKE": []},
    "field": {"ent_VALVE": ["ent_PAD"], "ent_STRAY": [], "ent_TWICE": ["ent_PAD"], "ent_PAD": [], "ent_YARD": []},
}
# the field's own register calls a yard of its own by the lake's name
SITES = {"home": {"ha_site=lake": ["ent_LAKE"]}, "field": {"site=pad7": ["ent_PAD"], "ha_site=lake": ["ent_YARD"]}}

FILE: dict[str, Any] = {
    "site": "lake",
    "store": "memory",
    "adapters": {"house": {"type": "log"}, "plant": {"type": "log"}},
    "lattice": {"url": "http://lattice", "namespace": "home", "scheme": "ha_site", "hierarchy": "location"},
    "policies": [{"name": "house", "match": {"action": "*"}}],
    "routes": [{"match": {"action": "*"}, "adapter": "house"}],
    "roles": {"adam": ["owner"]},
}
PAD: dict[str, Any] = {
    "namespace": "field",
    "place": "site=pad7",
    "policies": [{"name": "valves", "match": {"action": "valve.*"}, "approvals": 1, "approvers": ["operator"]}],
    "routes": [{"match": {"action": "valve.*"}, "adapter": "plant"}],
    "roles": {"nora": ["operator"]},
}


class Fake:
    def __init__(self) -> None:
        self.asked: list[str] = []
        self.down = ""  # a namespace that doesn't answer
        self.ways = {"home": ["location"], "field": ["equipment"]}  # each namespace's hierarchies

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.asked.append(req.url.path)
        _, _, _, ns, what, *rest = req.url.path.split("/")
        if ns == self.down:
            return httpx.Response(503)
        if what == "hierarchies":
            return httpx.Response(200, json={"hierarchies": [{"name": n} for n in self.ways[ns]]})
        if what == "lookup":
            return httpx.Response(200, json={"entities": SITES[ns].get(req.url.params["ref"], [])})
        have = LATTICE[ns]
        if rest[0] not in have:
            return httpx.Response(404, json={"error": "unknown entity"})
        if what == "entities" and rest[1:] == ["path"]:
            up = req.url.params.get("hierarchy")
            if up is None and len(self.ways[ns]) > 1:
                return httpx.Response(400, json={"error": f"which hierarchy? There are: {', '.join(self.ways[ns])}"})
            assert up is None or up in self.ways[ns], (ns, up)  # the field has none called location
            assert up or ns == "field"
        above = [{"id": x} for x in [*reversed(have[rest[0]]), rest[0]]]
        return httpx.Response(200, json={"id": rest[0], "paths": [above]})


def node(**kw: Any) -> tuple[HelmService, Fake]:
    svc = HelmService(Config.model_validate(FILE | kw), Database("memory"), MemoryBus("helm", "lake"))
    fake = Fake()
    svc.finder.transport = httpx.MockTransport(fake)  # type: ignore[union-attr]
    return svc, fake


async def test_a_command_goes_by_the_rules_of_its_own_project() -> None:
    svc, _ = node()
    svc.set_up("pad7", Setup.model_validate(PAD), "adam")
    valve = await svc.request("ent_VALVE", "valve.open", requested_by="bea")
    assert (valve.state, valve.policy, valve.adapter, valve.site) == ("pending", "valves", "plant", "pad7")
    assert (await svc.approve(valve.id, "nora")).state == "succeeded"
    lamp = await svc.request("ent_LAMP", "light.turn_on", requested_by="bea")
    assert (lamp.state, lamp.policy, lamp.adapter, lamp.site) == ("succeeded", "house", "house", "lake")


async def test_the_nodes_own_rules_never_decide_for_another_project() -> None:
    svc, _ = node()
    svc.set_up("pad7", Setup.model_validate(PAD), "adam")
    # the house allows anything, and the field has said nothing about this
    c = await svc.request("ent_VALVE", "switch.turn_on", requested_by="bea")
    assert c.state == "blocked" and "no policy allows this command" in c.reasons and c.adapter is None
    # in the field's namespace, at none of its sites
    c = await svc.request("ent_STRAY", "switch.turn_on", requested_by="bea")
    assert c.state == "blocked" and "can't tell that ent_STRAY is this node's own" in c.reasons[0]
    assert not calls(svc)


async def test_what_the_house_could_do_it_still_can() -> None:
    svc, _ = node()
    svc.set_up("pad7", Setup.model_validate(PAD), "adam")
    c = await svc.request("ent_LOOSE", "switch.turn_on", requested_by="bea")  # at no site, but in the node's namespace
    assert c.state == "succeeded" and c.policy == "house"


async def test_a_target_that_two_projects_have_is_refused() -> None:
    svc, _ = node()
    svc.set_up("pad7", Setup.model_validate(PAD), "adam")
    assert (await svc.request("ent_TWICE", "light.turn_on", requested_by="bea")).state == "blocked"
    assert (await svc.request("ent_NOWHERE", "light.turn_on", requested_by="bea")).state == "blocked"


async def test_a_project_that_doesnt_answer_leaves_nothing_to_guess() -> None:
    svc, fake = node()
    svc.set_up("pad7", Setup.model_validate(PAD), "adam")
    fake.down = "field"
    assert (await svc.request("ent_LAMP", "light.turn_on", requested_by="bea")).state == "blocked"


async def test_a_site_is_looked_for_in_its_own_project_only() -> None:
    svc, _ = node()
    svc.set_up("pad7", Setup.model_validate(PAD), "adam")
    c = await svc.request("ent_YARD", "light.turn_on", requested_by="bea")  # named lake in the field's register
    assert c.state == "blocked" and c.site is None


async def test_a_setup_that_is_left_out_leaves_its_things_to_nobody() -> None:
    svc, _ = node()
    svc.set_up("pad7", Setup.model_validate(PAD), "adam")
    file = FILE | {"policies": [*FILE["policies"], {"name": "valves", "match": {"action": "never"}}]}  # takes its name
    svc = HelmService(Config.model_validate(file), svc.db, MemoryBus("helm", "lake"))
    svc.finder.transport = httpx.MockTransport(Fake())  # type: ignore[union-attr]
    assert "pad7" in svc.left_out
    assert (await svc.request("ent_VALVE", "valve.open", requested_by="bea")).state == "blocked"


async def test_one_project_asks_lattice_no_more_than_before() -> None:
    svc, fake = node()
    svc.set_up("hewie", Setup.model_validate(PAD | {"namespace": "home", "place": "ha_site=hewie"}), "adam")
    await svc.request("ent_LAMP", "light.turn_on", requested_by="bea")
    assert fake.asked and all(p.endswith("/path") or p.endswith("/lookup") for p in fake.asked)


async def test_an_event_says_which_site_its_command_is_about() -> None:
    svc, _ = node()
    svc.set_up("pad7", Setup.model_validate(PAD), "adam")
    await svc.request("ent_VALVE", "valve.open", requested_by="bea")
    await svc.outbox.flush()
    [asked] = [e for e in svc.bus.published if e.kind == "control.command.requested"]  # type: ignore[attr-defined]
    own_registry().check(asked)
    assert asked.source.site == "lake" and asked.data["site"] == "pad7"


async def test_an_exercise_may_use_only_adapters_marked_for_one() -> None:
    adapters = FILE["adapters"] | {"sim": {"type": "log", "exercise": True}, "odd": {"type": "log", "exercise": "no"}}
    svc, _ = node(adapters=adapters)
    pretend = PAD | {"exercise": True}
    for adapter in ("plant", "odd"):
        real = pretend | {"routes": [{"match": {"action": "valve.*"}, "adapter": adapter}]}
        with pytest.raises(SetupError, match="isn't marked for exercises"):
            svc.set_up("pad7", Setup.model_validate(real), "adam", dry_run=True)
    svc.set_up("pad7", Setup.model_validate(pretend | {"routes": [{"match": {"action": "valve.*"}, "adapter": "sim"}]}), "adam")
    c = await svc.request("ent_VALVE", "valve.open", requested_by="bea")
    assert (c.state, c.adapter) == ("pending", "sim")


async def test_a_command_and_a_hold_say_whether_they_are_an_exercises() -> None:
    svc, _ = node(adapters=FILE["adapters"] | {"sim": {"type": "log", "exercise": True}})
    routes = [{"match": {"action": "valve.*"}, "adapter": "sim"}]
    svc.set_up("pad7", Setup.model_validate(PAD | {"exercise": True, "routes": routes}), "adam")
    made_up = await svc.request("ent_VALVE", "valve.open", requested_by="bea")
    lamp = await svc.request("ent_LAMP", "light.turn_on", requested_by="adam")
    await svc.hold("adam", command_id=made_up.id)
    for thing, site in (("ent_VALVE", "pad7"), ("ent_LAMP", "lake")):
        await svc.hold("adam", target=thing)
        await svc.hold("adam", site=site)
    api = TestClient(create_app(svc.cfg, svc))
    assert {c["id"]: c["exercise"] for c in api.get("/commands").json()} == {made_up.id: True, lamp.id: False}
    assert api.get(f"/commands/{made_up.id}").json()["exercise"] is True
    said = {h["command_id"] or h["target"] or h["site"]: h["exercise"] for h in api.get("/holds").json()}
    assert said == {made_up.id: True, "ent_VALVE": True, "pad7": True, "ent_LAMP": False, "lake": False}


async def test_an_exercise_never_shares_a_project_with_something_real() -> None:
    svc, _ = node()
    pretend = PAD | {"exercise": True, "routes": []}
    for own in (pretend | {"namespace": "home"}, {k: v for k, v in pretend.items() if k != "namespace"}):
        with pytest.raises(SetupError, match="other than this node's own"):
            svc.set_up("pad7", Setup.model_validate(own), "adam")
    svc.set_up("pad7", Setup.model_validate(PAD), "adam")
    more = pretend | {"policies": []}
    with pytest.raises(SetupError, match="pad7 in the same namespace"):
        svc.set_up("pad8", Setup.model_validate(more), "adam")


async def test_a_project_with_two_hierarchies_says_which_leads_up_to_its_sites() -> None:
    svc, fake = node()
    fake.ways["field"] = ["equipment", "routes"]
    silent = Setup.model_validate(PAD)
    svc.set_up("pad7", silent, "adam")
    lost = await svc.request("ent_VALVE", "valve.open", requested_by="bea")
    assert lost.state == "blocked" and "which hierarchy? There are: equipment, routes" in lost.reasons[0], lost.reasons
    [warned] = await svc.unplaced("pad7", silent)
    assert "equipment, routes" in warned and "every command at pad7 is refused" in warned

    said = Setup.model_validate(PAD | {"hierarchy": "equipment"})
    assert await svc.unplaced("pad7", said) == []
    svc.set_up("pad7", said, "adam")
    valve = await svc.request("ent_VALVE", "valve.open", requested_by="bea")
    assert (valve.state, valve.policy, valve.site) == ("pending", "valves", "pad7")
    [wrong] = await svc.unplaced("pad7", Setup.model_validate(PAD | {"hierarchy": "location"}))
    assert "no hierarchy location" in wrong


async def test_a_site_that_lattice_has_under_another_name_is_warned_about() -> None:
    svc, _ = node()
    assert await svc.unplaced("pad7", Setup.model_validate(PAD)) == []
    [lost] = await svc.unplaced("pad7", Setup.model_validate(PAD | {"place": None}))
    assert "field has nothing called ha_site=pad7 in Lattice" in lost and "as place in the setup" in lost


def test_a_warning_comes_with_the_setup_that_was_sent() -> None:
    svc, fake = node(http={"callers": [{"name": "service:onboard", "token": "o", "may": ["setup"]}]})
    fake.ways["field"] = ["equipment", "routes"]
    with TestClient(create_app(svc.file, svc), headers={"Authorization": "Bearer o"}) as http:
        r = http.put("/api/setups/pad7", params={"dry_run": True}, json=PAD)
        assert r.status_code == 200 and any("equipment, routes" in w for w in r.json()["warnings"]), r.text
        r = http.put("/api/setups/pad7", json=PAD | {"hierarchy": "routes"})
        assert r.status_code == 200 and not any("hierarch" in w for w in r.json()["warnings"]), r.text


def test_two_sites_of_a_project_cant_go_up_different_ways() -> None:
    svc, _ = node()
    svc.set_up("pad7", Setup.model_validate(PAD | {"hierarchy": "equipment"}), "adam")
    with pytest.raises(SetupError, match="pad8's setup goes up field by routes, and pad7's by equipment"):
        svc.set_up("pad8", Setup.model_validate({"namespace": "field", "hierarchy": "routes"}), "adam")
    with pytest.raises(SetupError, match="lattice.hierarchy in the config file"):
        svc.set_up("dock", Setup.model_validate({"hierarchy": "location"}), "adam")


def practice(**roles: list[str]) -> HelmService:
    """A house, and a made-up field that nora works at."""
    svc, _ = node(adapters=FILE["adapters"] | {"sim": {"type": "log", "exercise": True}},
                  policies=[{"name": "house", "match": {"action": "*"}, "approvals": 1}])
    setup = PAD | {"exercise": True, "routes": [{"match": {"action": "valve.*"}, "adapter": "sim"}],
                   "roles": {"nora": ["operator"], "omar": ["operator"], **roles}}
    svc.set_up("pad7", Setup.model_validate(setup), "adam")
    return svc


MADE_UP = "nora is made up for the exercise at pad7"


async def test_a_made_up_person_asks_for_nothing_real() -> None:
    svc = practice()
    seen = await svc.preview("ent_LAMP", "light.turn_on", requested_by="nora")
    assert not seen["allowed"] and any(MADE_UP in r for r in seen["reasons"])
    lamp = await svc.request("ent_LAMP", "light.turn_on", requested_by="nora")
    assert lamp.state == "blocked" and lamp.reasons == [f"{MADE_UP}, and ent_LAMP is at lake, which is real"]
    valve = await svc.request("ent_VALVE", "valve.open", requested_by="nora")
    assert valve.state == "pending" and (await svc.approve(valve.id, "omar")).state == "succeeded"


async def test_a_made_up_person_decides_and_stops_nothing_real() -> None:
    svc = practice()
    lamp = await svc.request("ent_LAMP", "light.turn_on", requested_by="adam")
    hold = await svc.hold("adam", target="ent_LAMP")
    for does in (
        svc.approve(lamp.id, "nora"),
        svc.reject(lamp.id, "nora", "No"),
        svc.reassign(lamp.id, "nora", "adam"),
        svc.hold("nora", command_id=lamp.id),
        svc.hold("nora", target="ent_LAMP"),
        svc.hold("nora", site="lake"),
        svc.lift(hold.id, "nora", "It is fine"),
    ):
        with pytest.raises(CommandError, match=MADE_UP):
            await does
    assert svc.get(lamp.id).state == "pending" and [h.id for h in svc.holds.active()] == [hold.id]
    for scope in ({"target": "ent_VALVE"}, {"site": "pad7"}):
        await svc.lift((await svc.hold("nora", **scope)).id, "nora", "Done")


async def test_whoever_is_real_takes_part_in_an_exercise_and_keeps_the_house() -> None:
    svc = practice(adam=["operator"], kim=["operator"])
    valve = await svc.request("ent_VALVE", "valve.open", requested_by="nora")
    assert (await svc.approve(valve.id, "adam")).state == "succeeded"
    assert (await svc.request("ent_LAMP", "light.turn_on", requested_by="adam")).state == "pending"
    # only the exercise names kim, but she signed in, so the provider knows her
    assert (await svc.request("ent_LAMP", "light.turn_on", requested_by="kim", requested_by_id="u-7")).state == "pending"
    assert (await svc.request("ent_LAMP", "light.turn_on", requested_by="kim")).state == "blocked"
    assert (await svc.request("ent_LAMP", "light.turn_on", requested_by="bea")).state == "pending"  # nothing here names her


async def test_somebody_of_a_real_site_is_not_made_up() -> None:
    svc, _ = node()
    svc.set_up("pad7", Setup.model_validate(PAD), "adam")
    assert (await svc.request("ent_LAMP", "light.turn_on", requested_by="nora")).state == "succeeded"


async def two() -> tuple[HelmService, dict[str, str]]:
    """A house where one light waits for a yes, and an exercise at a field with three valves that do."""
    asks = {"name": "ask", "match": {"action": "light.*"}, "approvals": 1, "approvers": ["owner"]}
    svc, _ = node(
        adapters=FILE["adapters"] | {"sim": {"type": "log", "exercise": True}}, policies=[asks, *FILE["policies"]]
    )
    pretend = PAD | {"exercise": True, "routes": [{"match": {"action": "valve.*"}, "adapter": "sim"}]}
    svc.set_up("pad7", Setup.model_validate(pretend), "adam")
    lamp = await svc.request("ent_LAMP", "light.turn_on", requested_by="bea")
    valves = [await svc.request("ent_VALVE", "valve.open", requested_by="bea") for _ in range(3)]
    return svc, {"lamp": lamp.id, "valve": valves[0].id}


async def test_each_list_can_be_of_one_project() -> None:
    svc, ids = await two()
    await svc.hold("adam", command_id=ids["valve"])
    await svc.hold("adam", target="ent_VALVE")
    await svc.hold("adam", site="lake")
    await svc.preview("ent_VALVE", "valve.open", {}, requested_by="bea")
    api = TestClient(create_app(svc.cfg, svc))

    def got(path: str, **ask: Any) -> list[Any]:
        r = api.get(path, params=ask)
        assert r.status_code == 200, r.text
        return list(r.json())

    home, field = got("/api/projects")
    assert home == {"name": "home", "sites": ["lake"], "exercise": False, "own": True, "open": 1, "urgent": 0}
    assert field == {"name": "field", "sites": ["pad7"], "exercise": True, "own": False, "open": 3, "urgent": 0}
    # the newest one alone, however many newer ones the field has
    assert [c["id"] for c in got("/commands", project="home", limit=1)] == [ids["lamp"]]
    assert len(got("/commands", project="field", state="pending")) == 3 and len(got("/commands", project="field", limit=2)) == 2
    assert [h["site"] for h in got("/holds", project="home")] == ["lake"] and len(got("/holds", project="field")) == 2
    assert [p["name"] for p in got("/api/policies", project="home")] == ["ask", "house"]
    assert [p["name"] for p in got("/api/policies", project="field")] == ["valves"]
    assert got("/api/setups", project="home") == [] and len(got("/api/setups", project="field")) == 1
    rows = {p: got("/audit", project=p) for p in ("home", "field")}
    assert sorted(r["seq"] for p in rows.values() for r in p) == [r["seq"] for r in got("/audit")], "each is in one project"
    assert {r["command_id"] for r in rows["home"]} == {ids["lamp"], got("/holds", project="home")[0]["id"]}
    assert {"previewed", "setup_changed", "hold_placed"} <= {r["event"] for r in rows["field"]}
    assert [r["seq"] for r in got("/audit", project="field", limit=2)] == [r["seq"] for r in rows["field"]][-2:]
    assert got("/commands", project="no-such") == []


async def test_one_project_has_nothing_to_pick() -> None:
    svc = HelmService(Config.model_validate(FILE | {"lattice": None}), Database("memory"), MemoryBus("helm", "lake"))
    [only] = TestClient(create_app(svc.cfg, svc)).get("/api/projects").json()
    assert (only["name"], only["sites"], only["own"]) == ("home", ["lake"], True)


async def test_the_console_opens_on_the_nodes_own_and_n_picks_another() -> None:
    svc, _ = await two()
    server = Server("http://helm", None, httpx.ASGITransport(app=create_app(svc.cfg, svc)))
    app = HelmConsole(server, splash=False, tab="commands")
    async with app.run_test(size=(120, 40)) as pilot:

        def line() -> str:
            return str(app.query_one("#commands .choices", Static).render())

        async def until(n: int) -> None:
            for _ in range(200):
                await pilot.pause(0.02)
                if len(app.rows["commands"]) == n:
                    return
            raise AssertionError(f"{len(app.rows['commands'])} commands, not {n}")

        await until(1)
        assert "home ▾" in line() and "●" not in line()
        await pilot.press("N", "down", "enter")
        await until(3)
        assert "field ▾" in line() and "● home: 1 command waits for approval" in line()
        await pilot.press("N", "end", "enter")
        await until(4)
        assert "all ▾" in line() and "●" not in line()
