"""MCP server, so agents can preview and request commands. Agents can't approve: approval is for people.

    helm mcp                                   # stdio
    helm mcp --transport http --port 8103      # streamable HTTP

Claude Code: ``claude mcp add helm -- helm mcp -c /etc/helm/helm.yaml``
"""

from __future__ import annotations

from typing import Any

from .models import CommandState
from .service import HelmService

INSTRUCTIONS = """Helm carries out commands on equipment (lights, locks, HVAC, valves) safely. Every command needs a
policy that allows it, passes limits and interlocks, and may need a person's approval before it runs. Always call
preview first and show the person what would happen. request_command only asks; it does not guarantee anything runs.
You cannot approve commands. Targets are Lattice entity ids."""


def build_server(svc: HelmService) -> Any:
    from fastmcp import FastMCP

    mcp = FastMCP(name="helm", instructions=INSTRUCTIONS)

    @mcp.tool
    def policies() -> list[dict[str, Any]]:
        """Every policy: what it matches, approvals needed, limits and interlocks."""
        return [p.model_dump(mode="json") for p in svc.policies.policies]

    @mcp.tool
    async def preview(target: str, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Dry run: which policy applies, what would block it, and exactly what would be sent. Changes nothing."""
        return await svc.preview(target, action, params, requested_by="agent")

    @mcp.tool
    async def request_command(target: str, action: str, reason: str, params: dict[str, Any] | None = None,
                              case_id: str | None = None, requested_by: str = "agent") -> dict[str, Any]:
        """Ask for a command. It runs at once only if its policy needs no approval; else it waits for a person."""
        return (await svc.request(target, action, params, requested_by=requested_by, reason=reason,
                                  case_id=case_id)).model_dump(mode="json")

    @mcp.tool
    def get_command(command_id: str) -> dict[str, Any]:
        """One command with its audit trail."""
        return svc.get(command_id).model_dump(mode="json") | {"audit": svc.audit.entries(command_id)}

    @mcp.tool
    def pending_commands() -> list[dict[str, Any]]:
        """Commands waiting for approval."""
        return [c.model_dump(mode="json") for c in svc.commands(CommandState.PENDING)]

    return mcp
