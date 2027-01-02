"""Setups: what each site adds to this node, given over the API instead of the config file (areed145/relay#115).

``PUT /api/setups/<site>`` takes a site's policies, routes and roles in the same shape as the config file, keeps them in
the store, and puts them to work without a restart. Sending a site's setup again replaces it whole, so what was left
out is gone and sending the same one twice changes nothing.

    policies: [{name: hewie-switches, match: {action: "switch.*"}, interlocks: [{type: site_reachable, site: hewie}]}]
    routes: [{match: {action: "switch.*"}, adapter: ha}]
    roles: {adam: [owner]}

A site's setup is about that site only: its policies and routes fit targets that Lattice has there, and its roles count for
those. Roles are kept as ``owner@hewie``, which is ``owner`` at hewie and nothing elsewhere. A target whose site can't be told is
refused where a site's rule would have decided.

``namespace`` says which project the site is part of: the namespace in Lattice that has its things, ``lattice.namespace`` when
left out, and ``place`` what the site itself is there (``site=pad7``). The file's own rules are for the node's own project, so a
target of another goes by its site's rules or is refused (areed145/relay#452).

``exercise: true`` says that the project isn't real. Then it needs a namespace of its own, and its routes may name only
adapters that the file marks ``exercise: true`` (areed145/relay#455).

The node's file comes first, then the sites in the order they first came. The first policy that fits decides, so a setup
can allow what was refused so far, but never loosen a policy that is already here. Adapters stay in the file: they hold
the addresses and secrets of equipment.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from .bus import Bus
from .config import Config, Route
from .db import Database, dumps, iso, loads, now
from .models import ActorKind
from .policy import Match, Policies, Policy, roles_at
from .reach import SiteFinder
from .second_person import SecondPersonConfig
from .settings import Model
from .signin import May

NAMESPACE = re.compile(r"[a-z][a-z0-9_-]*")  # as Lattice names them; it is part of an address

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


class NotTheirs(Exception):
    """A setup that whoever sends it may not touch: they are for exercises, and it is another site's or real."""


class Setup(Model):
    """What one site adds, in the config file's own shape."""

    namespace: str | None = Field(
        None, min_length=1, description="The namespace in Lattice with the site's things; the node's when left out"
    )
    place: str | None = Field(
        None,
        pattern=r"^[^=\s]+=\S.*$",
        description="What the site itself is in Lattice, as scheme=value; `lattice.scheme` with the site's name when left out",
    )
    hierarchy: str | None = Field(
        None, min_length=1, description="The hierarchy of that namespace that leads up to the site; needed when it has several"
    )
    exercise: bool = Field(False, description="The project isn't real: its routes may name only adapters marked for exercises")
    policies: list[Policy] = Field(default_factory=list)
    routes: list[Route] = Field(default_factory=list)
    roles: dict[str, list[str]] = Field(default_factory=dict)
    second_person: SecondPersonConfig | None = Field(None, description="The policies it takes two people to loosen there")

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


def _here(match: Match, site: str, what: str) -> Match:
    """The same match, for targets at the site that sent it."""
    if match.site not in (None, site):
        raise SetupError(f"{what} in {site}'s setup is for {match.site}: a setup is about its own site only")
    return match.model_copy(update={"site": site})


def _apart(file: Config, site: str, setup: Setup, real: dict[str | None, str]) -> None:
    """Refuse an exercise that shares a project with something real, or that could reach real equipment."""
    if setup.namespace in (None, file.lattice.namespace if file.lattice else None):
        raise SetupError(f"{site}'s setup is an exercise, so it needs a namespace other than this node's own")
    if other := real.get(setup.namespace):
        raise SetupError(f"{site}'s setup is an exercise, and {other} in the same namespace ({setup.namespace}) is not")
    for r in setup.routes:
        if (raw := file.adapters.get(r.adapter)) is not None and raw.get("exercise") is not True:
            raise SetupError(
                f"{site}'s setup is an exercise, and adapter {r.adapter!r} isn't marked for exercises in the node's file"
            )


def _one_way_up(file: Config, setups: dict[str, Setup]) -> None:
    """Refuse a hierarchy that says something else than another one for the same namespace."""
    ways: dict[str, tuple[str, str]] = {}
    for site, s in setups.items():
        if s.hierarchy is None:
            continue
        if s.namespace in (None, file.lattice.namespace if file.lattice else None):
            raise SetupError(f"{site} is in this node's own project, whose hierarchy is lattice.hierarchy in the config file")
        first, other = ways.setdefault(str(s.namespace), (s.hierarchy, site))
        if first != s.hierarchy:
            raise SetupError(f"{site}'s setup goes up {s.namespace} by {s.hierarchy}, and {other}'s by {first}")


def merge(file: Config, setups: dict[str, Setup], adapters: list[str], apart: frozenset[str] = frozenset()) -> Config:
    """The file's configuration with each site's setup after it, or ``SetupError`` naming what doesn't fit. The file's rules
    aren't about the sites ``apart``: those are in other projects."""
    owners = {p.name: "this node's config file" for p in file.policies}
    policies = [p.model_copy(update={"match": p.match.apart_from(apart)}) for p in file.policies]
    routes = [r.model_copy(update={"match": r.match.apart_from(apart)}) for r in file.routes]
    roles = {p: list(r) for p, r in file.roles.items()}
    _one_way_up(file, setups)
    real = {s.namespace: site for site, s in setups.items() if not s.exercise}
    for site, s in setups.items():
        if s.namespace and not NAMESPACE.fullmatch(s.namespace):
            raise SetupError(f"{site}'s setup has namespace {s.namespace!r}, which no namespace in Lattice can be called")
        if s.exercise:
            _apart(file, site, s, real)
        for p in s.policies:
            if had := owners.get(p.name):
                raise SetupError(f"policy {p.name!r} of {site}'s setup is already in {had}")
            owners[p.name] = f"{site}'s setup"
            policies.append(p.model_copy(update={"match": _here(p.match, site, f"policy {p.name!r}")}))
        for r in s.routes:
            if r.adapter not in adapters:
                raise SetupError(
                    f"{site}'s setup routes to adapter {r.adapter!r}, which this node doesn't have "
                    f"(have: {', '.join(sorted(adapters)) or 'none'}): add it to the node's config file"
                )
            routes.append(r.model_copy(update={"match": _here(r.match, site, f"the route to {r.adapter!r}")}))
        for person, held in s.roles.items():
            roles[person] = list(dict.fromkeys([*roles.get(person, []), *(f"{r}@{site}" for r in held)]))
    return file.model_copy(update={"policies": policies, "routes": routes, "roles": roles})


def warnings(cfg: Config, setup: Setup, site: str, placed: bool) -> list[str]:
    """What would load but leave commands stuck: a site Helm can't place anything at, and approvals from a role that nobody
    holds. ``placed`` is whether there is a Lattice to ask."""
    out = []
    if not placed and site != cfg.site:
        out = [f"this node has no lattice to ask what is at {site}, so it refuses every command there"]
    two = setup.second_person
    if two and two.policies and not two.role and not any(
            {May.SETUP, May.DECIDE} <= set(c.may or ()) and c.kind is ActorKind.PERSON for c in cfg.http.callers):
        out.append("no person may both decide and change a setup here, so nobody can agree to loosen a policy: "
                   "name a role under second_person")
    if cfg.sign_in:  # then people's own groups give them roles this node can't list
        return out
    held = {r for roles in cfg.roles.values() for r in roles_at(roles, site)}
    return out + [
        f"nobody holds {' or '.join(map(repr, p.approvers))}, so no one can approve under policy {p.name!r}"
        for p in setup.policies
        if (p.approvals or p.restart) and p.approvers and not held & set(p.approvers)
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
