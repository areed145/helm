"""The HTTP API and the console, served by ``helm serve`` (default port 8102).

Every route except ``/healthz`` and ``/`` needs ``Authorization: Bearer <HELM_TOKEN>`` when a token is set.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from . import __version__
from .config import Config
from .db import Database
from .models import Command, CommandState
from .node import guard, make_bus, mount_basics
from .service import CommandError, HelmService


class CommandIn(BaseModel):
    target: str = Field(examples=["ent_01JPORCH"])
    action: str = Field(examples=["light.turn_on"])
    params: dict[str, Any] = Field(default_factory=dict, examples=[{"brightness_pct": 40}])
    requested_by: str
    reason: str = ""
    case_id: str | None = None
    correlation: str | None = None


class PreviewIn(BaseModel):
    target: str
    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    requested_by: str = "api"


class DecisionIn(BaseModel):
    by: str
    note: str = ""


def build_service(cfg: Config) -> HelmService:
    return HelmService(cfg, Database(cfg.store), make_bus(cfg))


async def call(fn: Callable[[], Awaitable[Command]]) -> dict[str, Any]:
    try:
        return (await fn()).model_dump(mode="json")
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except CommandError as e:
        raise HTTPException(409, str(e)) from e


def create_app(cfg: Config, service: HelmService | None = None, *, start: bool = True) -> FastAPI:
    svc = service or build_service(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if start:
            await svc.start()
        try:
            yield
        finally:
            if start:
                await svc.stop()

    app = FastAPI(title="Helm", version=__version__, lifespan=lifespan,
                  description="Control: approval-gated commands to equipment, with interlocks, limits and an audit log.")
    app.state.service = svc
    g = guard(cfg.http.token)
    mount_basics(app, lambda: {"ok": True, "site": cfg.site, "relay": svc.bus.connected})

    @app.get("/api/info", dependencies=g)
    async def info() -> dict[str, Any]:
        return svc.info() | {"version": __version__}

    @app.get("/api/policies", dependencies=g)
    async def policies() -> list[dict[str, Any]]:
        return [p.model_dump(mode="json") for p in svc.policies.policies]

    @app.post("/commands/preview", dependencies=g)
    async def preview(body: PreviewIn) -> dict[str, Any]:
        return await svc.preview(body.target, body.action, body.params, requested_by=body.requested_by)

    @app.post("/commands", dependencies=g, status_code=201)
    async def request(body: CommandIn) -> dict[str, Any]:
        return await call(lambda: svc.request(body.target, body.action, body.params, requested_by=body.requested_by,
                                              reason=body.reason, case_id=body.case_id, correlation=body.correlation))

    @app.get("/commands", dependencies=g)
    async def commands(state: CommandState | None = None, target: str | None = None,
                       limit: int = Query(100, ge=1, le=1000)) -> list[dict[str, Any]]:
        return [c.model_dump(mode="json") for c in svc.commands(state, target, limit)]

    @app.get("/commands/{command_id}", dependencies=g)
    async def command(command_id: str) -> dict[str, Any]:
        async def go() -> Command:
            return svc.get(command_id)
        return await call(go) | {"audit": svc.audit.entries(command_id)}

    @app.post("/commands/{command_id}/approve", dependencies=g)
    async def approve(command_id: str, body: DecisionIn) -> dict[str, Any]:
        return await call(lambda: svc.approve(command_id, body.by, body.note))

    @app.post("/commands/{command_id}/reject", dependencies=g)
    async def reject(command_id: str, body: DecisionIn) -> dict[str, Any]:
        return await call(lambda: svc.reject(command_id, body.by, body.note))

    @app.post("/commands/{command_id}/cancel", dependencies=g)
    async def cancel(command_id: str, body: DecisionIn) -> dict[str, Any]:
        return await call(lambda: svc.cancel(command_id, body.by))

    @app.get("/api/states", dependencies=g)
    async def states(entity: str | None = None) -> list[dict[str, Any]]:
        """The newest state Relay reported for each entity, as the state interlock sees it."""
        if entity:
            s = svc.states.get(entity)
            if s is None:
                raise HTTPException(404, f"no state reported for {entity}")
            return [s.model_dump(mode="json")]
        return [s.model_dump(mode="json") for s in svc.states.all()]

    @app.get("/audit", dependencies=g)
    async def audit(command: str | None = None, limit: int = Query(200, ge=1, le=5000)) -> list[dict[str, Any]]:
        return svc.audit.entries(command, limit)

    @app.get("/audit/verify", dependencies=g)
    async def verify() -> dict[str, Any]:
        return svc.audit.verify()

    return app
