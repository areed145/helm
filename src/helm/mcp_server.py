"""MCP server, so agents can preview and request commands. Agents can't approve: approval is for people.

    helm mcp                                   # stdio
    helm mcp --transport http --port 8103      # streamable HTTP

Claude Code: ``claude mcp add helm -- helm mcp -c /etc/helm/helm.yaml``

Whoever comes through here is an agent. Over HTTP, once the config has ``http.callers``, an agent needs its own token
and is recorded under the name that token belongs to.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

from .by_project import ByProject
from .models import ActorKind, CommandState
from .service import HelmService
from .signin import Door, May

INSTRUCTIONS = """Helm carries out commands on equipment (lights, locks, HVAC, valves) safely. Every command needs a
policy that allows it, passes limits and interlocks, and may need a person's approval before it runs. Always call
preview first and show the person what would happen. When it says restart, the equipment is being started again: say
in the reason why it stopped and what was done. Two people then have to check and approve it. request_command only
asks; it does not guarantee anything runs. You cannot approve commands, nor call or lift a hold: while one is on,
commands to what it is on are blocked, so tell the person and don't ask again until it is lifted. Targets are Lattice
entity ids."""


def agent_name(given: str) -> str:
    """The name to record for a caller that only says who it is: always an agent's."""
    given = given.strip()
    return given if ActorKind.of(given) is not ActorKind.PERSON else f"agent:{given}" if given else "agent"


def build_server(svc: HelmService) -> Any:
    from fastmcp import FastMCP
    from fastmcp.server.auth import AccessToken, TokenVerifier
    from fastmcp.server.dependencies import get_access_token

    http = svc.cfg.http
    door = Door(None, [c for c in http.callers if c.kind is not ActorKind.PERSON], None, svc.roles_of)

    class Callers(TokenVerifier):
        async def verify_token(self, token: str) -> AccessToken | None:
            who = door.caller(token)
            if who is None or who.name is None or who.exercises is not None:  # one for exercises has the HTTP API only
                return None
            return AccessToken(token=token, client_id=who.name, scopes=[str(m) for m in who.may])

    def me(given: str) -> str:
        """Who is calling, once their token says so; else the agent they say they are."""
        token = get_access_token()
        if token is None:
            return agent_name(given)
        if May.REQUEST not in token.scopes:
            raise PermissionError(f"{token.client_id} may not request commands")
        if given not in ("agent", token.client_id):
            raise PermissionError(f"this token is {token.client_id}'s, so it can't act as {given}")
        return token.client_id

    @contextlib.asynccontextmanager
    async def connected(_: Any) -> AsyncIterator[None]:
        """Relay says which sites are heard and what things are now. ``helm serve`` sends the events."""
        link = asyncio.create_task(svc.bus.start())
        try:
            yield
        finally:
            link.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await link
            with contextlib.suppress(Exception):
                await svc.bus.close()

    mcp = FastMCP(name="helm", instructions=INSTRUCTIONS, lifespan=connected, auth=Callers() if http.callers else None)

    @mcp.tool
    def policies() -> list[dict[str, Any]]:
        """Every policy: what it matches, approvals needed, limits and interlocks."""
        return [p.model_dump(mode="json") for p in svc.in_force()]

    @mcp.tool
    async def preview(target: str, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Dry run: which policy applies, what would block it, and exactly what would be sent. Changes nothing."""
        return await svc.preview(target, action, params, requested_by=me("agent"))

    @mcp.tool
    async def request_command(target: str, action: str, reason: str, params: dict[str, Any] | None = None,
                              case_id: str | None = None, requested_by: str = "agent") -> dict[str, Any]:
        """Ask for a command. It runs at once only if its policy needs no approval; else it waits for a person."""
        return (await svc.request(target, action, params, requested_by=me(requested_by), reason=reason,
                                  case_id=case_id)).model_dump(mode="json")

    @mcp.tool
    async def get_command(command_id: str) -> dict[str, Any]:
        """One command with its audit trail and, while it waits, the holds on it, what it is checked for and what stops it now."""
        [cmd] = await svc.shown([svc.get(command_id)])
        return cmd | await svc.standing(command_id) | {"audit": svc.audit.entries(command_id)}

    @mcp.tool
    def list_projects() -> list[dict[str, Any]]:
        """The projects this Helm acts in: the namespace in Lattice (name), its sites, whether it is an exercise (not real), and
        how many commands wait for approval there."""
        return ByProject(svc).listed()

    @mcp.tool
    async def pending_commands(project: str | None = None) -> list[dict[str, Any]]:
        """Commands waiting for approval, each with the holds on it, optionally only those of one project from list_projects."""
        which = CommandState.PENDING
        return await svc.shown(ByProject(svc).commands(project, 100, state=which) if project else svc.commands(which))

    @mcp.tool
    async def active_holds() -> list[dict[str, Any]]:
        """What people have on hold now: a command, an entity or a whole site. Nothing on hold runs."""
        return await svc.shown_holds(svc.holds.active())

    @mcp.tool
    def get_measures(days: int = 7) -> dict[str, Any]:
        """How the commands asked for in the last days (up to 90) went: how many are in each state, how many were seen to
        work, and the median and longest time to approval, in seconds, with how many it is of."""
        return svc.measures(days).model_dump(mode="json")

    @mcp.tool
    async def catalog(target: str | None = None) -> list[dict[str, Any]]:
        """The actions each kind of thing has, such as lockable.lock, with the values they take. With a target, only those
        for it, each with what would stop it now. Prefer these to an adapter's own actions."""
        return svc.in_catalog() if target is None else await svc.catalog_for(target)

    @mcp.tool
    async def actions_for(target: str) -> list[dict[str, Any]]:
        """What can be asked of one entity now, each with the approvals it needs and what would stop it."""
        return await svc.actions(target)

    return mcp
