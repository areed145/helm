from __future__ import annotations

import json

import httpx
import pytest

from helm.adapters import AdapterError, HomeAssistantAdapter
from helm.bus import MemoryBus
from helm.db import Database, now
from helm.models import Command, CommandState
from helm.service import HelmService

from .conftest import config


def cmd(target: str, action: str, **params: object) -> Command:
    return Command(id="c", target=target, action=action, params=params, requested_by="t", created=now(), updated=now())


async def test_home_assistant_call() -> None:
    seen: list[httpx.Request] = []

    def handle(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=[{"entity_id": "light.porch", "state": "on"}])

    ha = HomeAssistantAdapter("lake", "http://ha:8123/", "tok", {"ent_PORCH": "light.porch"},
                              transport=httpx.MockTransport(handle))
    assert (await ha.dry_run(cmd("ent_PORCH", "light.turn_on")))["would"] == "POST http://ha:8123/api/services/light/turn_on"
    out = await ha.execute(cmd("ent_PORCH", "light.turn_on", brightness_pct=40))
    assert out["status"] == 200
    assert seen[0].url.path == "/api/services/light/turn_on" and seen[0].headers["authorization"] == "Bearer tok"
    assert json.loads(seen[0].content) == {"entity_id": "light.porch", "brightness_pct": 40}
    with pytest.raises(AdapterError, match="no Home Assistant entity"):
        await ha.dry_run(cmd("ent_OTHER", "light.turn_on"))
    with pytest.raises(AdapterError, match="domain"):
        await ha.dry_run(cmd("ent_PORCH", "turn_on"))


async def test_home_assistant_error() -> None:
    ha = HomeAssistantAdapter("lake", "http://ha", "t", {"e": "light.x"},
                              transport=httpx.MockTransport(lambda r: httpx.Response(400, text="bad service")))
    with pytest.raises(AdapterError, match="400"):
        await ha.execute(cmd("e", "light.explode"))


@pytest.mark.parametrize("params", [{k: "switch.pump"} for k in ("entity_id", "device_id", "area_id", "floor_id", "label_id")])
async def test_params_cant_name_what_to_act_on(params: dict[str, str]) -> None:
    sent: list[httpx.Request] = []
    ha = HomeAssistantAdapter("lake", "http://ha", "t", {"ent_PORCH": "light.porch"},
                              transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(200, json=[])))
    svc = HelmService(config(), Database("memory"), MemoryBus("helm", "lake"), adapters={"house": ha})
    got = await svc.request("ent_PORCH", "light.turn_on", params, requested_by="agent:seer")
    assert got.state is CommandState.BLOCKED and next(iter(params)) in got.reasons[0] and sent == []
    assert not (await svc.preview("ent_PORCH", "light.turn_on", params))["allowed"]
    with pytest.raises(AdapterError):
        await ha.execute(cmd("ent_PORCH", "light.turn_on", **params))


@pytest.mark.parametrize("action", ["light.../lock/unlock", "light.turn_on?x=1", "light.turn_on/x", "Light.turn_on", "light.a.b"])
async def test_an_action_cant_lead_to_another_service(action: str) -> None:
    ha = HomeAssistantAdapter("lake", "http://ha", "t", {"ent_DOOR": "lock.front_door"})
    with pytest.raises(AdapterError, match="must be <domain>.<service>"):
        await ha.dry_run(cmd("ent_DOOR", action))


def test_an_adapters_token_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAKE_HA_TOKEN", "s3")
    assert HomeAssistantAdapter("lake", "http://ha", "${LAKE_HA_TOKEN}").token == "s3"
    with pytest.raises(ValueError, match="has to be the whole value"):
        HomeAssistantAdapter("lake", "http://ha", "Bearer ${LAKE_HA_TOKEN}")
