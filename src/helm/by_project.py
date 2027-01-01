"""Lists of one project at a time (areed145/relay#553). A project is a namespace in Lattice and the sites whose things are in it.

A command is part of the project of the site its target is at, and a hold and an audit row follow what they are about. What no
setup says is part of another project is the node's own, so that nothing is ever in none.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .holds import EVERYWHERE
from .models import Command, CommandState, Hold
from .policy import Policy
from .setups import Stored

if TYPE_CHECKING:
    from .service import HelmService

OWN = "home"  # as lattice.namespace, on a node that has no Lattice
MOST = 100_000  # waiting commands to count
AT_ONCE = 500  # rows read at a time while looking for enough of one project's


class ByProject:
    """One project's rows of each list. Make one for each request: it remembers what a thing is part of."""

    def __init__(self, svc: HelmService) -> None:
        svc.in_force()  # by the setups as they are now
        self.svc = svc
        self._of: dict[str, str] = {}

    def of_site(self, site: str | None) -> str:
        return self.svc.projects.of_site(site or "") or OWN

    def of_command(self, c: Command) -> str:
        return self.of_site(c.site)

    async def _of_target(self, target: str) -> str:
        if target not in self._of:
            self._of[target] = self.of_site(await self.svc.where(target))
        return self._of[target]

    async def _of_what(self, command_id: str | None, target: str | None, site: str | None) -> str:
        """Of what a hold or an audit row says it is about: a site, a command or a thing."""
        if site is None and command_id is not None:
            try:
                return self.of_command(self.svc.get(command_id))
            except LookupError:
                pass  # such as a preview, which leaves only its audit row
        return await self._of_target(target) if site is None and target else self.of_site(site)

    # -- lists -----------------------------------------------------------------------------------------------
    def commands(self, project: str, limit: int, **which: Any) -> list[Command]:
        """The newest of a project's commands: however many newer ones the others have, it gets ``limit`` of its own."""
        read = max(limit, AT_ONCE)
        while True:
            rows = self.svc.commands(limit=read, **which)
            found = [c for c in rows if self.of_command(c) == project]
            if len(found) >= limit or len(rows) < read:
                return found[:limit]
            read *= 4

    async def holds(self, project: str, rows: list[Hold]) -> list[Hold]:
        return [h for h in rows if h.site == EVERYWHERE or await self._of_what(h.command_id, h.target, h.site) == project]

    async def audit(self, project: str, limit: int, command: str | None = None) -> list[dict[str, Any]]:
        """The newest ``limit`` audit rows about a project's commands, holds and setups, the oldest of them first."""
        read = max(limit, AT_ONCE)
        while True:
            rows = self.svc.audit.entries(command, read)
            found = [r for r in rows if await self._of_row(r) == project]
            if command or len(found) >= limit or len(rows) < read:
                return found[-limit:]
            read *= 4

    async def _of_row(self, r: dict[str, Any]) -> str:
        ref, about = str(r["command_id"]), r["detail"]
        if ref.startswith("setup:"):
            return self.of_site(ref.removeprefix("setup:"))
        return await self._of_what(about.get("command_id") or ref, about.get("target"), about.get("site"))

    def policies(self, project: str) -> list[Policy]:
        """Those that decide for its sites: the file's are for the node's own project."""
        return [p for p in self.svc.in_force() if self.of_site(p.match.site) == project]

    def setups(self, project: str) -> list[Stored]:
        return [s for s in self.svc.setups.all() if self.of_site(s.site) == project]

    # -- which there are -------------------------------------------------------------------------------------
    def listed(self) -> list[dict[str, Any]]:
        """Each project with its sites and how many commands wait for approval there, this node's own first."""
        own, setups = self.of_site(None), self.svc.setups.all()
        sites: dict[str, set[str]] = {own: {self.svc.cfg.site} if self.of_site(self.svc.cfg.site) == own else set()}
        for s in setups:
            sites.setdefault(self.of_site(s.site), set()).add(s.site)
        waiting = [self.of_command(c) for c in self.svc.commands(CommandState.PENDING, limit=MOST)]
        unreal = {self.of_site(s.site) for s in setups if s.setup.exercise}
        return [
            {
                "name": name,
                "sites": sorted(there),
                "exercise": name in unreal and name != own,
                "own": name == own,
                "open": waiting.count(name),
                "urgent": 0,
            }
            for name, there in sites.items()
        ]
