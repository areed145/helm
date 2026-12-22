from __future__ import annotations

from fastapi.testclient import TestClient

from helm.app import create_app
from helm.bus import MemoryBus
from helm.db import Database
from helm.service import HelmService

from .conftest import config

H = {"Authorization": "Bearer t"}


def test_api_round_trip() -> None:
    cfg = config(http={"token": "t"})
    with TestClient(create_app(cfg, HelmService(cfg, Database("memory"), MemoryBus()))) as c:
        assert c.get("/healthz").json()["ok"] is True
        assert c.get("/commands").status_code == 401
        assert "<title>Helm</title>" in c.get("/web").text
        assert "terminal" in c.get("/").text and c.get("/terminal/session").status_code == 401
        p = c.post("/commands/preview", headers=H, json={"target": "ent_DOOR", "action": "lock.unlock"}).json()
        assert p["allowed"] and p["approvals_needed"] == 2
        r = c.post("/commands", headers=H, json={"target": "ent_DOOR", "action": "lock.unlock", "requested_by": "adam"})
        assert r.status_code == 201 and r.json()["state"] == "pending"
        cid = r.json()["id"]
        assert c.post(f"/commands/{cid}/approve", headers=H, json={"by": "adam"}).status_code == 409
        c.post(f"/commands/{cid}/approve", headers=H, json={"by": "bea"})
        assert [x["id"] for x in c.get("/commands", headers=H, params={"state": "pending"}).json()] == [cid]
        detail = c.get(f"/commands/{cid}", headers=H).json()
        assert [a["event"] for a in detail["audit"]] == ["requested", "approved"]
        assert c.get("/audit/verify", headers=H).json()["ok"] is True
        assert c.get("/commands/nope", headers=H).status_code == 404
        assert len(c.get("/api/policies", headers=H).json()) == 4
