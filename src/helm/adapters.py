"""Adapters: the only code that touches equipment. Each one turns a command into a call on one kind of system.

An adapter type is a plug-in in the ``helm.adapters`` entry-point group. Helm ships ``log`` (records the call and
changes nothing, for trying policies out) and ``homeassistant`` (calls a Home Assistant service). Work adapters, such
as OPC UA writes through a DMZ broker, are planned plug-ins.

    adapters:
      lake-ha: {type: homeassistant, url: "http://homeassistant.local:8123", token: "${LAKE_HA_TOKEN}",
                entities: {lattice: "http://lattice:8095", namespace: home, scheme: ha_entity}}
    routes:
      - {match: {action: "light.*"}, adapter: lake-ha}
"""

from __future__ import annotations

import os
from typing import Any, Protocol

import httpx

from .entities import EntityError, EntityMap, entity_map
from .models import Command
from .plugins import load


class AdapterError(RuntimeError):
    pass


class Adapter(Protocol):
    name: str

    async def dry_run(self, cmd: Command) -> dict[str, Any]:
        """What ``execute`` would do, without doing it. Raise ``AdapterError`` if it could not."""
        ...

    async def execute(self, cmd: Command) -> dict[str, Any]: ...


def _env(v: str) -> str:
    """``${NAME}`` reads the environment, so secrets stay out of config files."""
    return os.environ.get(v[2:-1], "") if v.startswith("${") and v.endswith("}") else v


class LogAdapter:
    """Changes nothing. Every call is recorded in ``calls``, and the audit log shows it like any other."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[dict[str, Any]] = []

    async def dry_run(self, cmd: Command) -> dict[str, Any]:
        return {"would": f"log {cmd.action} on {cmd.target}", "params": cmd.params}

    async def execute(self, cmd: Command) -> dict[str, Any]:
        call = {"target": cmd.target, "action": cmd.action, "params": cmd.params}
        self.calls.append(call)
        return {"logged": True}


class HomeAssistantAdapter:
    """Calls ``POST /api/services/<domain>/<service>`` on Home Assistant. ``action`` is ``<domain>.<service>``.

    ``entities`` says which Home Assistant entity a Lattice id is: a fixed map, or a Lattice lookup (see
    ``helm.entities``). A target with no single entity is refused, and so is a service in another domain than the
    entity's own (``lock.unlock`` on a ``light.*`` entity), so a wrong mapping can't send a command to the wrong kind
    of equipment.
    """

    def __init__(self, name: str, url: str, token: str, entities: dict[str, Any] | EntityMap | None = None,
                 timeout: float = 10.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.name = name
        self.url = url.rstrip("/")
        self.token = _env(token)
        self.entities = entity_map(entities)
        self.timeout = timeout
        self.transport = transport

    async def _request(self, cmd: Command) -> tuple[str, dict[str, Any]]:
        domain, _, service = cmd.action.partition(".")
        if not domain or not service:
            raise AdapterError(f"action {cmd.action!r} must be <domain>.<service>")
        try:
            entity_id = await self.entities(cmd.target)
        except EntityError as e:
            raise AdapterError(f"{e} (adapter {self.name!r})") from e
        if entity_id.split(".", 1)[0] != domain and domain != "homeassistant":
            raise AdapterError(f"{cmd.target} is {entity_id}, which {cmd.action} can't act on")
        return f"/api/services/{domain}/{service}", {"entity_id": entity_id, **cmd.params}

    async def dry_run(self, cmd: Command) -> dict[str, Any]:
        path, body = await self._request(cmd)
        return {"would": f"POST {self.url}{path}", "body": body}

    async def execute(self, cmd: Command) -> dict[str, Any]:
        path, body = await self._request(cmd)
        async with httpx.AsyncClient(base_url=self.url, timeout=self.timeout, transport=self.transport,
                                     headers={"Authorization": f"Bearer {self.token}"}) as http:
            r = await http.post(path, json=body)
        if r.status_code >= 400:
            raise AdapterError(f"Home Assistant answered {r.status_code}: {r.text[:300]}")
        return {"status": r.status_code, "changed": r.json() if r.content else []}


def build_adapter(name: str, raw: dict[str, Any]) -> Adapter:
    opts = {k: v for k, v in raw.items() if k != "type"}
    kind = raw.get("type", "log")
    if kind == "log":
        return LogAdapter(name)
    if kind == "homeassistant":
        return HomeAssistantAdapter(name, **opts)
    cls = load("helm.adapters", kind)
    adapter: Adapter = cls(name, **opts)
    return adapter
