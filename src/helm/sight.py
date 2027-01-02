"""What a caller for exercises sees and may ask: its own sites' commands and holds, and nothing that is real.

Such a caller gets the routes in ``ROUTES`` and no other, so a new route is closed to it until somebody has thought of what it
would show. Everybody else sees everything, as before.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException, Request

from .models import Command, Hold

if TYPE_CHECKING:
    from .service import HelmService

log = logging.getLogger("helm.sight")

ROUTES = {
    "GET": {"/api/me", "/api/cards", "/api/setups/{site}", "/commands", "/commands/{command_id}", "/holds", "/waiting-changes"},
    "PUT": {"/api/setups/{site}"},
    "DELETE": {"/api/setups/{site}"},
    "POST": {"/commands/preview", "/commands", "/holds", "/holds/{hold_id}/lift",
             "/waiting-changes/{change_id}/agree", "/waiting-changes/{change_id}/turn-down",
             *(f"/commands/{{command_id}}/{does}" for does in ("approve", "reject", "cancel", "reassign"))},
}  # fmt: skip
AT_ONCE = 500  # rows read at a time while looking for enough of theirs


class Sight:
    """What one caller may see. ``only`` has the sites of the exercises it is for, None for anybody else."""

    def __init__(self, svc: HelmService, only: list[str] | None) -> None:
        self.svc = svc
        self.sites = None if only is None else svc.exercises() & set(only)

    def of(self, site: str | None) -> bool:
        return self.sites is None or site in self.sites

    def command(self, command_id: str) -> Command:
        """The command, or ``LookupError`` as for one that isn't there."""
        cmd = self.svc.get(command_id)
        if not self.of(cmd.site):
            raise LookupError(f"no command {command_id!r}")
        return cmd

    def commands(self, limit: int, **which: Any) -> list[Command]:
        if self.sites is None:
            return self.svc.commands(limit=limit, **which)
        read = max(limit, AT_ONCE)
        while True:
            rows = self.svc.commands(limit=read, **which)
            found = [c for c in rows if self.of(c.site)]
            if len(found) >= limit or len(rows) < read:
                return found[:limit]
            read *= 4

    def change(self, change_id: str) -> None:
        """``LookupError`` for a change that isn't theirs, as for one that isn't there."""
        if not self.of(self.svc.changes.get(change_id)["site"]):
            raise LookupError(f"no change {change_id!r}")

    def hold(self, hold_id: str) -> Hold:
        """The hold, or ``LookupError`` as for one that isn't there."""
        hold = self.svc.holds.get(hold_id)
        if not self.holds([hold]):
            raise LookupError(f"no hold {hold_id!r}")
        return hold

    def holds(self, rows: list[Hold]) -> list[Hold]:
        return rows if self.sites is None else [h for h in rows if h.only_at in self.sites]

    async def about(self, name: str | None, target: str | None = None, site: str | None = None,
                    command: str | None = None) -> None:
        """Refuse a request about anything that isn't theirs, before anything is looked up for it."""
        if self.sites is None:
            return
        try:
            fine = (site is None or self.of(site)) and (command is None or bool(self.command(command)))
        except LookupError:
            fine = False
        if not fine or (target is not None and not self.of(await self.svc.where(target))):
            log.warning("%s is for exercises only, and asked about %s", name, target or site or command)
            raise HTTPException(403, f"{name} is for exercises only, and {target or site or command} isn't part of one")


def fence(request: Request, name: str | None, sight: Sight) -> None:
    """Refuse a caller for exercises a route that isn't for it, and what isn't its own on one that is."""
    if getattr(request.scope.get("route"), "path", None) not in ROUTES.get(request.method, ()):
        raise HTTPException(403, f"{name} is for exercises only, and this isn't part of one")
    ids = request.path_params
    try:
        if "command_id" in ids:
            sight.command(ids["command_id"])
        if "hold_id" in ids:
            sight.hold(ids["hold_id"])
        if "change_id" in ids:
            sight.change(ids["change_id"])
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    if request.method == "GET" and "site" in ids and not sight.of(ids["site"]):
        raise HTTPException(404, f"no setup for site {ids['site']!r}")
