"""``site_reachable``: refuse a command to equipment at a site nobody is hearing from.

A command sent to a cut-off site at best times out, and at worst reports success for something that never happened.
Relay's hub knows which sites it hears (``relay.sites``); Lattice knows where a thing is. This interlock puts the two
together, at request time and again right before the adapter runs, like every interlock.

    lattice: {url: "http://lattice:8095", namespace: home, scheme: ha_site, token: "${LATTICE_TOKEN}"}
    policies:
      - name: house-switches
        match: {action: "switch.*"}
        interlocks: [{type: site_reachable}]                  # the site is looked up from the target
      - name: hewie-pump
        match: {target: "ent_01JPUMP"}
        interlocks: [{type: site_reachable, site: hewie}]     # or named here, with no Lattice to ask

Helm refuses by default, so anything short of "the target is at a site that is being heard" blocks: a quiet site, one
never heard from, a target whose site can't be found, or Relay or Lattice not answering. The node's own site needs no
link, so it is always reachable.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Protocol
from urllib.parse import quote

import httpx
from pydantic import field_validator

from .adapters import NotKnown
from .bus import Bus
from .db import iso, now
from .models import Command
from .settings import Model, env


class LatticeConfig(Model):
    """Where to ask what site a target is at, and what another system calls it."""

    url: str
    namespace: str
    scheme: str = "site"  # the identifier that names a site entity with Relay's site name
    hierarchy: str | None = None  # the hierarchy that leads up to the site (default: the ontology's own choice)
    token: str = ""
    timeout: float = 5.0

    @field_validator("token")
    @classmethod
    def _env(cls, v: str) -> str:
        return env(v) or ""


class Projects:
    """The namespaces of Lattice that this node's things are in: its own, and those that sites' setups name. An id says
    nothing about which one it is in, so each is asked, but only when there is more than one."""

    def __init__(self, own: str = "") -> None:
        self.own = own
        self.others: dict[str, str] = {}  # each site that is in another project, and its namespace
        self.unreal: set[str] = set()  # those of exercises
        self.places: dict[str, str] = {}  # what a site's setup says is the site itself: ``site=pad7``
        self.hierarchies: dict[str, str] = {}  # another namespace, and the hierarchy a setup says leads up to its sites

    def of_site(self, site: str) -> str:
        return self.others.get(site, self.own)

    async def of_target(self, http: httpx.AsyncClient, root: str, target: str) -> str:
        """The one namespace that has a target, or ``NotKnown``: one that several have could be either thing. What something real
        has is real, whatever an exercise's namespace answers."""
        if not self.others:
            return self.own
        names = dict.fromkeys([self.own, *self.others.values()])
        for some in ([n for n in names if n not in self.unreal], [n for n in names if n in self.unreal]):
            at = [f"{root}/api/ns/{quote(n, safe='')}/entities/{quote(target, safe='')}" for n in some]
            got = await asyncio.gather(*(http.get(url) for url in at))
            for r in got:
                if r.status_code != 404:
                    r.raise_for_status()
            have = [n for n, r in zip(some, got, strict=True) if r.status_code != 404]
            if len(have) > 1:
                raise NotKnown(f"Lattice has {target} in {' and '.join(have)}")
            if have:
                return have[0]
        raise NotKnown(f"Lattice doesn't know {target}")


class SiteFinder(Protocol):
    async def project_of(self, target: str) -> str:
        """The namespace a target is in. Raise ``NotKnown`` when that isn't known for sure."""
        ...

    async def site_of(self, target: str, sites: list[str]) -> str | None:
        """Which of ``sites`` the target is at, or ``None`` when that isn't known. ``NotKnown`` says why, when Lattice did."""
        ...

    async def hierarchy_wanted(self, ns: str, up: str | None) -> str | None:
        """What is wrong with finding a namespace's sites up the hierarchy ``up``, if anything is."""
        ...

    async def place_wanted(self, ns: str, site: str, place: str | None) -> str | None:
        """What is wrong with looking a site up as ``place``, if anything is."""
        ...

    async def current(self, entity: str) -> str:
        """The id Lattice has for an entity now, which is another one after a merge."""
        ...

    async def above(self, target: str) -> set[str]:
        """The target and everything it is part of."""
        ...

    async def feeding(self, thing: str, relations: list[str]) -> set[str]:
        """What feeds a thing, anything in it or anything it is part of, what feeds that in turn, and what each of those is part
        of, along relations that point from a thing to what feeds it."""
        ...


MOST_FED = 200  # how many things that feed another are followed; with more, nobody can say
MOST_RELATIONS = 100_000
MOST_PATHS = 20  # how many ways up Lattice gives; with that many, there can be more


class LatticeSites:
    """Finds a target's site, and what it is part of, by walking up from it in Lattice. Where a thing is can change, so
    nothing is cached."""

    def __init__(self, cfg: LatticeConfig, transport: httpx.AsyncBaseTransport | None = None,
                 projects: Projects | None = None) -> None:
        self.cfg = cfg
        self.root = cfg.url.rstrip("/")
        self.projects = projects or Projects(cfg.namespace)
        self.transport = transport
        self._tls = httpx.create_ssl_context()  # slow to make, and a list of held commands asks many times

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(headers={"Authorization": f"Bearer {self.cfg.token}"} if self.cfg.token else {},
                                 timeout=self.cfg.timeout, transport=self.transport, verify=self._tls)

    async def _in(self, http: httpx.AsyncClient, target: str) -> tuple[str, str]:
        """The namespace a target is in, and its address."""
        ns = await self.projects.of_target(http, self.root, target)
        return ns, f"{self.root}/api/ns/{ns}"

    async def project_of(self, target: str) -> str:
        async with self._http() as http:
            return (await self._in(http, target))[0]

    def _up(self, ns: str) -> str | None:
        """The hierarchy to go by in a namespace. Another project's ontology has its own, so the node's says nothing about it."""
        return self.cfg.hierarchy if ns == self.projects.own else self.projects.hierarchies.get(ns)

    async def _paths(self, http: httpx.AsyncClient, ns: str, base: str, target: str) -> list[list[dict[str, Any]]]:
        """Every way up from a target, each from the top down to it."""
        up = self._up(ns)
        params = {"hierarchy": up} if up else {}
        r = await http.get(f"{base}/entities/{quote(target, safe='')}/path", params=params)
        if r.status_code == 404:
            raise NotKnown(f"Lattice doesn't know {target}")
        if r.status_code == 400:  # its ontology has several hierarchies and nobody said which, or not the one that was named
            raise NotKnown(f"Lattice says of {ns}: {_said(r)}")
        r.raise_for_status()
        return list(r.json()["paths"])

    async def hierarchy_wanted(self, ns: str, up: str | None) -> str | None:
        """What is wrong with going up by ``up`` in a namespace, where None leaves it to the ontology. None when nothing is,
        or when Lattice doesn't answer or doesn't have the namespace yet."""
        try:
            async with self._http() as http:
                r = await http.get(f"{self.root}/api/ns/{ns}/hierarchies")
                r.raise_for_status()
                have = [str(h["name"]) for h in r.json()["hierarchies"]]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return None
        if up is None and len(have) > 1:
            return f"{ns} has the hierarchies {', '.join(have)} in Lattice, and nothing says which leads up to a site"
        if up is not None and up not in have:
            return f"{ns} has no hierarchy {up} in Lattice (it has: {', '.join(have) or 'none'})"
        return None

    async def place_wanted(self, ns: str, site: str, place: str | None) -> str | None:
        """What is wrong with looking a site up as ``place``, or by its name when that is None. None as for a hierarchy."""
        ref = place or f"{self.cfg.scheme}={site}"
        try:
            async with self._http() as http:
                r = await http.get(f"{self.root}/api/ns/{ns}/lookup", params={"ref": ref})
                r.raise_for_status()
                return None if r.json()["entities"] else f"{ns} has nothing called {ref} in Lattice"
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return None

    async def current(self, entity: str) -> str:
        async with self._http() as http:
            _, base = await self._in(http, entity)
            r = await http.get(f"{base}/entities/{quote(entity, safe='')}")
        if r.status_code == 404:
            raise NotKnown(f"Lattice doesn't know {entity}")
        r.raise_for_status()
        return str(r.json()["id"])

    async def above(self, target: str) -> set[str]:
        async with self._http() as http:
            paths = await self._paths(http, *(await self._in(http, target)), target)
        if len(paths) >= MOST_PATHS:
            raise NotKnown(f"{target} is part of too many things to follow them all")
        return {str(step["id"]) for path in paths for step in path}

    async def _inside(self, http: httpx.AsyncClient, ns: str, base: str, thing: str) -> set[str]:
        """Everything that is part of a thing, however deep."""
        up = self._up(ns)
        r = await http.get(f"{base}/entities/{quote(thing, safe='')}/tree",
                           params={"depth": 12, "limit": 1000} | ({"hierarchy": up} if up else {}))
        r.raise_for_status()
        out, todo = set(), list(r.json()["roots"])
        while todo:
            node = todo.pop()
            out.add(str(node["id"]))
            if node.get("more"):
                raise NotKnown(f"{thing} has too many things in it to follow them all")
            todo += node.get("children") or []
        return out

    async def feeding(self, thing: str, relations: list[str]) -> set[str]:
        async with self._http() as http:
            ns, base = await self._in(http, thing)
            r = await http.get(f"{base}/ontology")
            r.raise_for_status()
            if unknown := sorted(set(relations) - set(r.json().get("relations") or {})):  # a misspelled one would cover nothing
                raise NotKnown(f"{ns} has no relation {', '.join(unknown)} in Lattice")
            feeders: dict[str, set[str]] = {}
            for kind in relations:
                r = await http.get(f"{base}/relations", params={"type": kind, "at": iso(now()) or "", "limit": MOST_RELATIONS})
                r.raise_for_status()
                body = r.json()
                if body["total"] > len(body["relations"]):
                    raise NotKnown(f"{ns} has too many {kind} relations to follow them all")
                for x in body["relations"]:
                    feeders.setdefault(str(x["from_entity"]), set()).add(str(x["to_entity"]))

            async def above(entity: str) -> set[str]:
                paths = await self._paths(http, ns, base, entity)
                if len(paths) >= MOST_PATHS:
                    raise NotKnown(f"{entity} is part of too many things to follow them all")
                return {str(step["id"]) for path in paths for step in path}

            out: set[str] = set()
            seen = front = await above(thing) | await self._inside(http, ns, base, thing)
            while front:
                found = {f for e in front for f in feeders.get(e, ())} - out
                if len(out) + len(found) > MOST_FED:
                    raise NotKnown(f"too many things feed {thing} to follow them all")
                # what a feeder is part of feeds it too: starting the whole starts the part
                found = found.union(*await asyncio.gather(*(above(f) for f in found)))
                front, out, seen = found - seen, out | found, seen | found
        return out

    async def site_of(self, target: str, sites: list[str]) -> str | None:
        async with self._http() as http:
            ns, base = await self._in(http, target)
            above = {step["id"] for path in await self._paths(http, ns, base, target) for step in path}
            at = []
            for site in sites:
                if self.projects.of_site(site) != ns:  # whatever this namespace calls by its name is something else
                    continue
                r = await http.get(f"{base}/lookup", params={"ref": self.projects.places.get(site, f"{self.cfg.scheme}={site}")})
                r.raise_for_status()
                if above & set(r.json()["entities"]):
                    at.append(site)
        return at[0] if len(at) == 1 else None  # at two sites at once is not an answer


def _said(r: httpx.Response) -> str:
    try:
        return str(r.json()["error"])
    except (ValueError, KeyError, TypeError):
        return f"error {r.status_code}"


class LatticeNames:
    """Finds what another system calls a target, from the target's identifiers in Lattice (``ha_entity=lake/light.porch``)."""

    def __init__(self, cfg: LatticeConfig, transport: httpx.AsyncBaseTransport | None = None,
                 projects: Projects | None = None) -> None:
        self.cfg = cfg
        self.projects = projects or Projects(cfg.namespace)
        self.transport = transport

    async def name_of(self, target: str, scheme: str, site: str) -> str:
        headers = {"Authorization": f"Bearer {self.cfg.token}"} if self.cfg.token else {}
        async with httpx.AsyncClient(headers=headers, timeout=self.cfg.timeout, transport=self.transport) as http:
            root = self.cfg.url.rstrip("/")
            base = f"{root}/api/ns/{await self.projects.of_target(http, root, target)}"
            r = await http.get(f"{base}/entities/{quote(target, safe='')}")
            if r.status_code == 404:
                raise NotKnown("Lattice doesn't know it")
            r.raise_for_status()
            got = r.json()
            if got["id"] != target:  # merged: a policy that names the id it has now would not have been asked
                raise NotKnown(f"it is {got['id']} in Lattice now, so ask for that")
            names = {str(v) for m in got["members"] for s, v in m["identifiers"] if s == scheme}
            here = sorted(n.removeprefix(f"{site}/") for n in names if n.startswith(f"{site}/"))
            if len(here) != 1:
                raise NotKnown(f"Lattice has {', '.join(here) or 'none'} for it at {site}")
            r = await http.get(f"{base}/lookup", params={"ref": f"{scheme}={site}/{here[0]}"})
            r.raise_for_status()
            if set(owners := r.json()["entities"]) != {target}:  # a policy for the one says nothing about the other
                raise NotKnown(f"{here[0]} is {' and '.join(owners) or 'nothing'} in Lattice")
        return here[0]


class SiteReachable:
    def __init__(self, bus: Bus, finder: SiteFinder | None = None, site: str | None = None) -> None:
        if site is None and finder is None:
            raise ValueError("the site_reachable interlock needs a site, or lattice in the config to find it")
        self.bus, self.finder, self.site = bus, finder, site

    def says(self) -> str:
        return f"{self.site or 'its site'} can be reached"

    async def check(self, cmd: Command, at: datetime) -> str | None:
        if self.site == self.bus.site:
            return None
        try:
            known: dict[str, dict[str, Any]] = {s["site"]: s for s in await self.bus.sites()}
        except Exception as e:
            return f"can't tell which sites are reachable: Relay did not answer ({type(e).__name__})"
        site = self.site
        if site is None:
            assert self.finder is not None
            try:
                site = await self.finder.site_of(cmd.target, sorted({*known, self.bus.site}))
            except NotKnown as e:
                return f"can't tell which site {cmd.target} is at: {e}"
            except Exception as e:
                return f"can't tell which site {cmd.target} is at: Lattice did not answer ({type(e).__name__})"
            if site is None:
                return f"can't tell which site {cmd.target} is at"
            if site == self.bus.site:
                return None
        st = known.get(site)
        if st is None:
            return f"site {site} is not one Relay listens for"
        if st["status"] == "online":
            return None
        heard = f"last heard {st['last_seen']}" if st.get("last_seen") else "never heard from"
        return f"site {site} is not reachable: {heard}"
