"""Setups: what each site adds to this node, given over the API instead of the config file (areed145/relay#115).

``PUT /api/setups/<site>`` takes a site's policies, routes and roles in the same shape as the config file, keeps them in
the store, and puts them to work without a restart. Sending a site's setup again replaces it whole, so what was left
out is gone and sending the same one twice changes nothing.

    policies: [{name: hewie-switches, match: {action: "switch.*"}, interlocks: [{type: site_reachable, site: hewie}]}]
    routes: [{match: {action: "switch.*"}, adapter: ha}]
    roles: {adam: [owner]}

The node's file comes first, then the sites in the order they first came. The first policy that fits decides, so a setup
can allow what was refused so far, but never loosen a policy that is already here. Adapters stay in the file: they hold
the addresses and secrets of equipment.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from .bus import Bus
from .config import Config, Route
from .db import Database, dumps, iso, loads, now
from .policy import Policies, Policy
from .reach import SiteFinder
from .settings import Model

DDL = """
CREATE TABLE IF NOT EXISTS helm_setups (
  seq  {serial},
  site TEXT NOT NULL UNIQUE,
  body TEXT NOT NULL,
  at   TEXT NOT NULL,
  by   TEXT NOT NULL
)
"""


class SetupError(ValueError):
    """A setup that conflicts with what is here: a name that is taken, an adapter this node doesn't have."""


class Setup(Model):
    """What one site adds, in the config file's own shape."""

    policies: list[Policy] = Field(default_factory=list)
    routes: list[Route] = Field(default_factory=list)
    roles: dict[str, list[str]] = Field(default_factory=dict)

    def stored(self) -> dict[str, Any]:
        """As it was sent, without the defaults a later release may change."""
        return self.model_dump(mode="json", exclude_unset=True)

    def names(self) -> dict[str, list[str]]:
        """What it holds, by name: for its event, and for a person who wants to know what changed."""
        return {
            "policies": [p.name for p in self.policies],
            "routes": [f"{r.match.action} on {r.match.target} by {r.adapter}" for r in self.routes],
            "people": sorted(self.roles),
        }


class Stored(BaseModel):
    """A site's setup as it is kept."""

    site: str
    at: str
    by: str
    setup: Setup


class Plan(BaseModel):
    """What sending a setup did, or would do."""

    site: str
    changed: bool
    names: dict[str, list[str]]
    warnings: list[str] = Field(default_factory=list)


class Running:
    """What the node decides by: the file with every setup added."""

    def __init__(self, cfg: Config, bus: Bus, finder: SiteFinder | None) -> None:
        self.cfg = cfg
        try:
            self.policies = Policies(cfg.policies, bus, finder)
        except (LookupError, TypeError) as e:  # an interlock that isn't installed, or an option it doesn't take
            raise ValueError(f"an interlock can't be built: {e.args[0] if e.args else e}") from e


def merge(file: Config, setups: dict[str, Setup], adapters: list[str]) -> Config:
    """The file's configuration with each site's setup after it, or ``SetupError`` naming what doesn't fit."""
    owners = {p.name: "this node's config file" for p in file.policies}
    policies, routes = list(file.policies), list(file.routes)
    roles = {p: list(r) for p, r in file.roles.items()}
    for site, s in setups.items():
        for p in s.policies:
            if had := owners.get(p.name):
                raise SetupError(f"policy {p.name!r} of {site}'s setup is already in {had}")
            owners[p.name] = f"{site}'s setup"
            policies.append(p)
        for r in s.routes:
            if r.adapter not in adapters:
                raise SetupError(
                    f"{site}'s setup routes to adapter {r.adapter!r}, which this node doesn't have "
                    f"(have: {', '.join(sorted(adapters)) or 'none'}): add it to the node's config file"
                )
            routes.append(r)
        for person, held in s.roles.items():
            roles[person] = list(dict.fromkeys([*roles.get(person, []), *held]))
    return file.model_copy(update={"policies": policies, "routes": routes, "roles": roles})


def warnings(cfg: Config, setup: Setup) -> list[str]:
    """What would load but leave commands stuck: approvals from a role that nobody holds."""
    if cfg.sign_in:  # then people's own groups give them roles this node can't list
        return []
    held = {r for roles in cfg.roles.values() for r in roles}
    return [
        f"nobody holds {' or '.join(map(repr, p.approvers))}, so no one can approve under policy {p.name!r}"
        for p in setup.policies
        if p.approvals and p.approvers and not held & set(p.approvers)
    ]


class SetupStore:
    """Every site's setup, in the order the sites first came."""

    def __init__(self, db: Database) -> None:
        self.db = db
        db.script(DDL)

    def rows(self) -> list[dict[str, Any]]:
        return [r | {"body": loads(r["body"])} for r in self.db.query("SELECT * FROM helm_setups ORDER BY seq")]

    def all(self) -> list[Stored]:
        return [Stored(site=r["site"], at=r["at"], by=r["by"], setup=r["body"]) for r in self.rows()]

    def put(self, site: str, setup: Setup, by: str) -> None:
        body, at = dumps(setup.stored()), iso(now())
        if not self.db.execute("UPDATE helm_setups SET body = ?, at = ?, by = ? WHERE site = ?", (body, at, by, site)):
            self.db.execute("INSERT INTO helm_setups (site, body, at, by) VALUES (?, ?, ?, ?)", (site, body, at, by))

    def remove(self, site: str) -> None:
        self.db.execute("DELETE FROM helm_setups WHERE site = ?", (site,))
