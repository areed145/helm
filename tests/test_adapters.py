from __future__ import annotations

import json

import httpx
import pytest

from helm.adapters import AdapterError, HomeAssistantAdapter
from helm.db import now
from helm.models import Command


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
    with pytest.raises(AdapterError, match="not in the adapter's entities map"):
        await ha.dry_run(cmd("ent_OTHER", "light.turn_on"))
    with pytest.raises(AdapterError, match="domain"):
        await ha.dry_run(cmd("ent_PORCH", "turn_on"))


async def test_home_assistant_error() -> None:
    ha = HomeAssistantAdapter("lake", "http://ha", "t", {"e": "light.x"},
                              transport=httpx.MockTransport(lambda r: httpx.Response(400, text="bad service")))
    with pytest.raises(AdapterError, match="400"):
        await ha.execute(cmd("e", "light.explode"))
