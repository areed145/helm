"""What each site adds to a node over the API, without a restart (areed145/relay#115)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from relay import Envelope, Source

from helm.app import create_app
from helm.bus import MemoryBus, own_registry
from helm.config import Config
from helm.db import Database
from helm.service import CommandError, HelmService
from helm.setups import Setup, SetupError

from .conftest import calls, config

HEWIE: dict[str, Any] = {
    "policies": [{"name": "pumps", "match": {"action": "pump.*"}, "approvals": 1, "approvers": ["owner"]}],
    "routes": [{"match": {"action": "pump.*"}, "adapter": "house"}],
    "roles": {"adam": ["owner"]},
}


def bare(**kw: Any) -> Config:
    """A node with its adapter, and no site in its config."""
    return Config.model_validate({"site": "lake", "store": "memory", "adapters": {"house": {"type": "log"}}} | kw)


class Places:
    """A pretend Lattice: where each target is. Anything it wasn't told of is at hewie."""

    def __init__(self, **at: str | None) -> None:
        self.at = at

    async def site_of(self, target: str, sites: list[str]) -> str | None:
        site = self.at.get(target, "hewie")
        return site if site in sites else None

    async def current(self, entity: str) -> str:
        return entity

    async def above(self, target: str) -> set[str]:
        return {target}


def node(cfg: Config | None = None, db: Database | None = None, places: Places | None = None) -> HelmService:
    return HelmService(cfg or bare(), db or Database("memory"), MemoryBus("helm", "lake"), finder=places or Places())


def setup(**kw: Any) -> Setup:
    return Setup.model_validate(HEWIE | kw)


async def test_a_node_with_no_site_refuses_until_one_is_set_up() -> None:
    svc = node()
    assert (await svc.request("ent_P", "pump.start", requested_by="bea")).state == "blocked"
    plan = svc.set_up("hewie", setup(), "service:onboard")
    assert plan.changed and plan.names["policies"] == ["pumps"] and not plan.warnings
    cmd = await svc.request("ent_P", "pump.start", requested_by="bea")
    assert cmd.state == "pending"
    assert (await svc.approve(cmd.id, "adam")).state == "succeeded" and len(calls(svc)) == 1
    svc.take_down("hewie", "adam")
    assert (await svc.request("ent_P", "pump.start", requested_by="bea")).state == "blocked"


async def test_every_change_is_audited_and_published() -> None:
    svc = node()
    svc.set_up("hewie", setup(), "adam")
    assert not svc.set_up("hewie", setup(), "bea").changed  # the same again: nothing to record
    svc.set_up("hewie", setup(roles={}), "adam")
    svc.take_down("hewie", "adam")
    rows = svc.audit.entries("setup:hewie")
    assert [r["event"] for r in rows] == ["setup_changed", "setup_changed", "setup_removed"]
    assert rows[0]["detail"] == HEWIE and svc.audit.verify()["ok"]
    await svc.outbox.flush()
    registry = own_registry()
    sent: list[Envelope] = svc.bus.published  # type: ignore[attr-defined]
    assert [e.kind for e in sent] == ["control.setup.changed", "control.setup.changed", "control.setup.removed"]
    for e in sent:
        registry.check(e)
    assert sent[0].source == Source(service="helm", site="lake")


async def test_a_setup_cant_loosen_what_is_already_there() -> None:
    svc = node(config())
    svc.set_up("hewie", Setup.model_validate({"policies": [{"name": "anything", "match": {"action": "*"}}]}), "adam")
    assert (await svc.request("ent_D", "lock.unlock", requested_by="cal")).state == "pending"  # still two approvals
    svc.set_up(
        "mesa", Setup.model_validate({"policies": [{"name": "fans", "match": {"action": "fan.*"}, "approvals": 1}]}), "adam"
    )
    svc.set_up("hewie", Setup.model_validate({"policies": [{"name": "fans2", "match": {"action": "fan.*"}}]}), "adam")
    assert [p.name for p in svc.policies.policies][-2:] == ["fans2", "fans"]  # a site keeps its place when it changes


def pumps(name: str, approvals: int) -> Setup:
    """Two sites that share an action and a role's name, and nothing else."""
    who = {"north": {"nia": ["control"]}, "south": {"sol": ["control"], "sue": ["control"]}}[name]
    return Setup.model_validate({"roles": who, "routes": HEWIE["routes"], "policies": [
        {"name": f"{name}-pumps", "match": {"action": "pump.*"}, "approvals": approvals, "approvers": ["control"]}]})  # fmt: skip


def two(**kw: Any) -> tuple[HelmService, Places]:
    places = Places(ent_N="north", ent_S="south", ent_LOST=None)
    svc = node(bare(**kw), places=places)
    svc.set_up("north", pumps("north", 1), "adam")
    svc.set_up("south", pumps("south", 2), "adam")
    return svc, places


async def test_a_sites_rules_and_roles_are_for_that_site_only() -> None:
    """The first field's one approval decided for the second, and its people could give it (areed145/relay#342)."""
    svc, _ = two()
    c = await svc.request("ent_S", "pump.start", requested_by="bea")
    assert (c.policy, c.approvals_needed, c.site) == ("south-pumps", 2, "south")
    with pytest.raises(CommandError, match="one of the roles .'control'. at south"):
        await svc.approve(c.id, "nia")
    with pytest.raises(CommandError, match="at south"):
        await svc.reject(c.id, "nia", "no")
    await svc.approve(c.id, "sol")
    assert (await svc.approve(c.id, "sue")).state == "succeeded"
    n = await svc.request("ent_N", "pump.start", requested_by="bea")
    assert n.policy == "north-pumps" and (await svc.approve(n.id, "nia")).state == "succeeded"


async def test_a_target_whose_site_cant_be_told_is_refused() -> None:
    svc, _ = two(policies=[{"name": "file", "match": {"action": "fan.*"}}],
                 routes=[{"adapter": "house", "match": {"action": "fan.*"}}])
    c = await svc.request("ent_LOST", "pump.start", requested_by="bea")
    assert c.state == "blocked" and c.reasons == ["can't tell which site ent_LOST is at, so nor which site's rules it goes by"]
    assert (await svc.request("ent_LOST", "fan.on", requested_by="bea")).state == "succeeded"  # the file's rule comes first
    alone = HelmService(bare(), Database("memory"), MemoryBus("helm", "lake"))  # and no Lattice to ask
    assert "no lattice to ask what is at hewie" in alone.set_up("hewie", setup(), "adam").warnings[0]
    assert (await alone.request("ent_P", "pump.start", requested_by="bea")).state == "blocked"


async def test_a_looser_rule_after_a_sites_own_does_not_decide_when_the_site_is_not_known() -> None:
    rules = [{"name": "strict", "match": {"action": "pump.*", "site": "south"}, "interlocks": [{"type": "lockout"}]},
             {"name": "loose", "match": {"action": "pump.*"}}]  # fmt: skip
    svc = node(bare(policies=rules, routes=[{"adapter": "house"}]), places=Places(ent_LOST=None, ent_S="south", ent_N="lake"))
    said = {t: (await svc.request(t, "pump.start", requested_by="bea")).state.value for t in ("ent_LOST", "ent_S", "ent_N")}
    assert said == {"ent_LOST": "blocked", "ent_S": "blocked", "ent_N": "succeeded"}


async def test_with_one_site_there_is_nothing_to_ask() -> None:
    bus = MemoryBus("helm", "lake")
    svc = HelmService(bare(), Database("memory"), bus)
    assert not svc.set_up("lake", setup(), "adam").warnings
    c = await svc.request("ent_P", "pump.start", requested_by="bea")
    assert c.site == "lake" and (await svc.approve(c.id, "adam")).state == "succeeded"
    bus.site_status = [{"site": "lake"}, {"site": "mesa"}]  # Relay hears another site: it may be there
    assert (await svc.request("ent_P", "pump.start", requested_by="bea")).state == "blocked"


async def test_what_moved_while_it_waited_is_asked_for_again() -> None:
    svc, places = two()
    c = await svc.request("ent_N", "pump.start", requested_by="bea")
    places.at["ent_N"] = "south"
    c = await svc.approve(c.id, "nia")
    assert c.state == "blocked" and "ent_N was at north when this was asked for, and is at south now, so ask again" in c.reasons
    assert calls(svc) == []


async def test_a_command_from_before_goes_by_its_own_sites_rules() -> None:
    """It waited with the first site's one approval when this Helm was installed, and no site of its own."""
    svc, _ = two(roles={"max": ["control"]})
    c = await svc.request("ent_S", "pump.start", requested_by="bea")
    c.site, c.policy, c.approvals_needed = None, "north-pumps", 1
    svc._save(c)
    with pytest.raises(CommandError, match="at south"):
        await svc.approve(c.id, "nia")
    c = await svc.approve(c.id, "max")  # control everywhere
    assert c.state == "blocked" and "it goes by policy south-pumps now" in c.reasons[0] and calls(svc) == []
    n = await svc.request("ent_S", "pump.start", requested_by="bea")
    n.site = None
    svc._save(n)
    assert (await svc.reject(n.id, "sol", "not today")).state == "rejected"


async def test_a_hold_is_lifted_by_the_people_of_its_site() -> None:
    svc, places = two()
    for h in (await svc.hold("bea", target="ent_S"), await svc.hold("bea", site="south")):
        with pytest.raises(CommandError, match="control"):
            await svc.lift(h.id, "nia", "fine")
        assert (await svc.lift(h.id, "sol", "fine")).lifted_by == "sol"
    places.at["ent_S"] = None
    lost = await svc.hold("bea", target="ent_S")
    with pytest.raises(CommandError, match="control"):
        await svc.lift(lost.id, "sol", "fine")


async def test_what_a_person_is_offered_goes_by_the_things_site() -> None:
    own = {"name": "lamps", "match": {"action": "light.*"}, "approvals": 1, "approvers": ["control"], "own_approval": ["ent_S"]}
    ha = {"type": "homeassistant", "url": "http://ha", "token": "t", "entities": {"ent_S": "light.s"}}
    svc = node(bare(adapters={"house": ha}), places=Places(ent_S="south"))
    part = {"policies": [own], "routes": [{"adapter": "house"}], "roles": {"sol": ["control"]}}
    svc.set_up("south", Setup.model_validate(part), "adam")
    svc.set_up("north", Setup.model_validate({"roles": {"nia": ["control"]}}), "adam")
    assert [(await svc.actions("ent_S", by))[0]["own_approval"] for by in ("sol", "nia")] == [True, False]
    svc.finder = Places(ent_S=None)
    [on, off] = await svc.actions("ent_S", "sol")
    assert not on["allowed"] and "can't tell which site ent_S is at" in on["reasons"][0] and not off["own_approval"]


async def test_a_role_from_a_sign_in_can_be_for_one_site() -> None:
    svc, _ = two(sign_in={"issuer": "https://id", "audience": ["helm"], "roles": {"n-control": ["control@north"]}})
    c = await svc.request("ent_S", "pump.start", requested_by="bea")
    with pytest.raises(CommandError, match="at south"):
        await svc.approve(c.id, "kim", roles=["control@north"])
    n = await svc.request("ent_N", "pump.start", requested_by="bea")
    assert (await svc.approve(n.id, "kim", roles=["control@north"])).state == "succeeded"


def test_what_doesnt_fit_is_refused_and_changes_nothing() -> None:
    svc = HelmService(config(), Database("memory"), MemoryBus("helm", "lake"))
    for part, says in [
        ({"policies": [{"name": "locks"}]}, "config file"),
        ({"policies": [{"name": "x"}, {"name": "x"}]}, "hewie's setup"),
        ({"routes": [{"adapter": "scada"}]}, "scada"),
        ({"policies": [{"name": "x", "match": {"site": "mesa"}}]}, "its own site only"),
    ]:
        with pytest.raises(SetupError, match=says):
            svc.set_up("hewie", setup(**part), "adam")
    for bad in ({"type": "nope"}, {"type": "window", "from": "07:00"}, {"type": "site_reachable"}):
        with pytest.raises(ValueError):
            svc.set_up("hewie", setup(policies=[{"name": "x", "interlocks": [bad]}]), "adam")
    assert not svc.setups.rows() and not svc.audit.entries()
    with pytest.raises(LookupError):
        svc.take_down("hewie", "adam")


def test_a_dry_run_only_checks_and_says_who_could_not_approve() -> None:
    svc = node()
    plan = svc.set_up("hewie", setup(roles={}), "adam", dry_run=True)
    assert plan.warnings == ["nobody holds 'owner', so no one can approve under policy 'pumps'"]
    assert plan.changed and not svc.policies.policies and not svc.setups.rows() and not svc.audit.entries()


def test_a_setup_survives_a_restart_and_the_file_wins(tmp_path: Path) -> None:
    db = Database(f"sqlite:///{tmp_path}/h.db")
    node(db=db).set_up("hewie", setup(), "adam")
    assert [p.name for p in node(db=db).policies.policies] == ["pumps"]
    svc = node(bare(policies=[{"name": "pumps", "match": {"action": "pump.*"}, "approvals": 2}]), db)
    assert [p.approvals for p in svc.policies.policies] == [2]
    assert not svc.health()["ok"] and "pumps" in svc.health()["detail"]


def test_only_a_caller_given_it_by_name_may_set_up() -> None:
    with TestClient(create_app(bare())) as c:  # open to all, but not for this
        assert c.put("/api/setups/hewie", json=HEWIE).status_code == 403
        assert c.get("/api/setups").json() == []
    callers = [{"name": "service:onboard", "token": "on-t", "may": ["setup"]}, {"name": "adam", "token": "adam-t"}]
    with TestClient(create_app(bare(http={"token": "shared", "callers": callers}))) as c:
        ours, adam, shared = ({"Authorization": f"Bearer {t}"} for t in ("on-t", "adam-t", "shared"))
        for who in (adam, shared):
            assert c.put("/api/setups/hewie", json=HEWIE, headers=who).status_code == 403
            assert c.delete("/api/setups/hewie", headers=who).status_code == 403
        assert c.put("/api/setups/hewie?dry_run=true", json=HEWIE, headers=ours).json()["changed"]
        assert c.get("/api/setups/hewie", headers=ours).status_code == 404
        assert c.put("/api/setups/hewie", json=HEWIE, headers=ours).json()["changed"]
        got = c.get("/api/setups/hewie", headers=shared).json()
        assert got["by"] == "service:onboard" and got["setup"] == HEWIE
        body = {"target": "ent_P", "action": "pump.start"}
        assert c.post("/commands", json=body, headers=ours).status_code == 403  # setting up is all it may do
        assert c.put("/api/setups/Hewie", json=HEWIE, headers=ours).status_code == 422
        assert c.put("/api/setups/hewie", json={"adapters": {}}, headers=ours).status_code == 422
        assert c.put("/api/setups/mesa", json=HEWIE, headers=ours).status_code == 409
        assert c.delete("/api/setups/hewie", headers=ours).status_code == 200
        assert c.delete("/api/setups/hewie", headers=ours).status_code == 404


def test_an_agent_can_never_be_given_it() -> None:
    with pytest.raises(ValueError, match="agent"):
        bare(http={"callers": [{"name": "agent:seer", "token": "t", "may": ["request", "setup"]}]})


async def test_two_helms_on_one_database_go_by_the_same_setup() -> None:
    db = Database("memory")
    serve, mcp = node(db=db), node(db=db)  # as ``helm serve`` and ``helm mcp`` are
    free = {"policies": [{"name": "pumps", "match": {"action": "pump.*"}}]}
    serve.set_up("hewie", setup(**free), "adam")
    assert (await mcp.request("ent_P", "pump.start", requested_by="agent:seer")).state == "succeeded"
    serve.set_up("hewie", setup(), "adam")  # now it takes a yes
    assert not (await mcp.preview("ent_P", "pump.start"))["approvals_needed"] == 0
    waits = await mcp.request("ent_P", "pump.start", requested_by="agent:seer")
    assert waits.state == "pending" and mcp.roles_of("adam") == ["owner@hewie"]
    serve.take_down("hewie", "adam")
    assert (await mcp.request("ent_P", "pump.start", requested_by="agent:seer")).state == "blocked"
    assert mcp.roles_of("adam") == [] and len(calls(mcp)) == 1


async def test_a_setup_changed_elsewhere_counts_when_a_command_is_approved() -> None:
    db = Database("memory")
    one, other = node(db=db), node(db=db)
    one.set_up("hewie", setup(), "adam")
    asked = await other.request("ent_P", "pump.start", requested_by="bea")
    one.set_up("hewie", setup(policies=[HEWIE["policies"][0] | {"interlocks": [{"type": "lockout", "reason": "work"}]}]), "adam")
    done = await other.approve(asked.id, "adam")
    assert done.state == "blocked" and done.reasons == ["work"] and calls(other) == []


async def test_lifting_a_site_hold_takes_the_role_a_setup_elsewhere_names() -> None:
    db = Database("memory")
    one, other = node(db=db), node(db=db)
    one.set_up("hewie", setup(), "adam")
    hold = await one.hold("bea", site="hewie")
    with pytest.raises(CommandError, match="needs one of the roles"):
        await other.lift(hold.id, "sam", "looks fine", roles=[])
    assert (await other.lift(hold.id, "adam", "looks fine")).lifted_by == "adam"


async def test_a_command_whose_route_changed_while_it_waited_has_to_be_asked_for_again() -> None:
    db, bus = Database("memory"), MemoryBus("helm", "lake")
    svc = HelmService(bare(adapters={"house": {"type": "log"}, "spare": {"type": "log"}}), db, bus, finder=Places())
    svc.set_up("hewie", setup(), "adam")
    asked = await svc.request("ent_P", "pump.start", requested_by="bea")
    svc.set_up("hewie", setup(routes=[{"match": {"action": "pump.*"}, "adapter": "spare"}]), "adam")
    done = await svc.approve(asked.id, "adam")
    assert done.state == "blocked" and done.reasons == ["it goes to adapter spare now, not house, so ask again"]
    assert calls(svc) == []
    again = await svc.request("ent_P", "pump.start", requested_by="bea")
    svc.set_up("hewie", setup(routes=[]), "adam")
    gone = await svc.approve(again.id, "adam")
    assert gone.state == "blocked" and gone.reasons == ["no adapter handles pump.start on ent_P now, so ask again"]
