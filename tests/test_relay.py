"""Across a real Relay: a command's events land in JetStream as control.<site>.command.*."""

from __future__ import annotations

from pathlib import Path

from relay import Relay

from helm.bus import RelayBus
from helm.db import Database, parse_time
from helm.mcp_server import build_server
from helm.service import HelmService
from helm.setups import Setup

from .conftest import config
from .natsutil import apply_streams, eventually, nats_server


async def test_command_events_over_relay(tmp_path: Path) -> None:
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["control"], site="lake")
        svc = HelmService(config(), Database("memory"), RelayBus("helm", "lake", [url]))
        await svc.connect()
        try:
            await svc.request("ent_PORCH", "light.turn_on", requested_by="seer", correlation="case_1")
            await eventually(lambda: svc.outbox.unsent() == 0)
            async with Relay("t", "lake", servers=[url]) as r:
                envs = await r.replay("control.lake.>", limit=10)
            assert [e.kind for e in envs] == ["control.command.requested", "control.command.started",
                                              "control.command.succeeded"]
            assert [e.time for e in envs] == [
                parse_time(r["at"]) for r in svc.db.query("SELECT at FROM helm_events ORDER BY seq")]
            assert envs[0].entities == ["ent_PORCH"] and envs[0].correlation == "case_1"
        finally:
            await svc.stop()


async def test_an_agent_over_mcp_asks_where_a_sites_rules_hold(tmp_path: Path) -> None:
    """With no Lattice, only Relay can say that there is no other site, and ``helm mcp`` runs beside ``helm serve``."""
    from fastmcp import Client as McpClient

    with nats_server(tmp_path) as url:
        await apply_streams(url, ["control"], site="lake")
        svc = HelmService(config(policies=[]), Database("memory"), RelayBus("helm", "lake", [url]))
        svc.set_up("lake", Setup.model_validate({"policies": [{"name": "lights", "match": {"action": "light.*"}}]}), "adam")
        assert "can't tell which site" in (await svc.preview("ent_PORCH", "light.turn_on"))["reasons"][0]  # not connected yet
        async with McpClient(build_server(svc)) as c:
            await eventually(lambda: svc.bus.connected)
            said = await c.call_tool("preview", {"target": "ent_PORCH", "action": "light.turn_on"})
        assert said.data["allowed"], said.data
        assert not svc.bus.connected
