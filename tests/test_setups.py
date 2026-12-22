"""What each site adds to a node over the API, without a restart (areed145/relay#115)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from relay import Envelope, Registry, Source

from helm.app import create_app
from helm.bus import MemoryBus
from helm.config import Config
from helm.db import Database
from helm.service import HelmService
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


def node(cfg: Config | None = None, db: Database | None = None) -> HelmService:
    return HelmService(cfg or bare(), db or Database("memory"), MemoryBus("helm", "lake"))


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
    registry = Registry.from_paths([Path(__file__).parent.parent / "examples" / "kinds"])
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


def test_what_doesnt_fit_is_refused_and_changes_nothing() -> None:
    svc = node(config())
    for part, says in [
        ({"policies": [{"name": "locks"}]}, "config file"),
        ({"policies": [{"name": "x"}, {"name": "x"}]}, "hewie's setup"),
        ({"routes": [{"adapter": "scada"}]}, "scada"),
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
