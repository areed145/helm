"""Across a real Relay: a command's events land in JetStream as control.<site>.command.*."""

from __future__ import annotations

from pathlib import Path

from relay import Relay

from helm.bus import RelayBus
from helm.db import Database
from helm.service import HelmService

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
            assert envs[0].entities == ["ent_PORCH"] and envs[0].correlation == "case_1"
        finally:
            await svc.stop()


async def test_state_from_relay(tmp_path: Path) -> None:
    """A Home Assistant state event published at the lake reaches the state interlock through a durable consumer."""
    cfg = config(policies=[{"name": "lock", "match": {"action": "lock.lock"},
                            "interlocks": [{"type": "state", "entity": "binary_sensor.front_door", "is": "off"}]}],
                 state={"subjects": ["ha.lake.state.changed"]})
    with nats_server(tmp_path) as url:
        await apply_streams(url, ["control", "ha"], site="lake")
        svc = HelmService(cfg, Database("memory"), RelayBus("helm", "lake", [url]))
        await svc.connect()
        try:
            async with Relay("home-assistant", "lake", servers=[url]) as ha:
                await ha.publish("ha.state.changed", {"entity_id": "binary_sensor.front_door", "old_state": None,
                                                      "new_state": {"state": "off", "attributes": {}}},
                                 entities=["lt-frontdoor"])
            await eventually(lambda: svc.states.get("lt-frontdoor") is not None)
            c = await svc.request("lt-frontlock", "lock.lock", requested_by="seer")
            assert c.state.value == "succeeded", c.reasons
        finally:
            await svc.stop()
