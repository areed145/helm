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

from datetime import datetime
from typing import Any, Protocol
from urllib.parse import quote

import httpx
from pydantic import field_validator

from .adapters import NotKnown
from .bus import Bus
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


class SiteFinder(Protocol):
    async def site_of(self, target: str, sites: list[str]) -> str | None:
        """Which of ``sites`` the target is at, or ``None`` when that isn't known."""
        ...

    async def current(self, entity: str) -> str:
        """The id Lattice has for an entity now, which is another one after a merge."""
        ...

    async def above(self, target: str) -> set[str]:
        """The target and everything it is part of."""
        ...


MOST_PATHS = 20  # how many ways up Lattice gives; with that many, there can be more


class LatticeSites:
    """Finds a target's site, and what it is part of, by walking up from it in Lattice. Where a thing is can change, so
    nothing is cached."""

    def __init__(self, cfg: LatticeConfig, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg
        self.transport = transport
        self._tls = httpx.create_ssl_context()  # slow to make, and a list of held commands asks many times

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=f"{self.cfg.url.rstrip('/')}/api/ns/{self.cfg.namespace}",
                                 headers={"Authorization": f"Bearer {self.cfg.token}"} if self.cfg.token else {},
                                 timeout=self.cfg.timeout, transport=self.transport, verify=self._tls)

    async def _paths(self, http: httpx.AsyncClient, target: str) -> list[list[dict[str, Any]]]:
        """Every way up from a target, each from the top down to it."""
        params = {"hierarchy": self.cfg.hierarchy} if self.cfg.hierarchy else {}
        r = await http.get(f"/entities/{quote(target, safe='')}/path", params=params)
        if r.status_code == 404:
            raise NotKnown(f"Lattice doesn't know {target}")
        r.raise_for_status()
        return list(r.json()["paths"])

    async def current(self, entity: str) -> str:
        async with self._http() as http:
            r = await http.get(f"/entities/{quote(entity, safe='')}")
        if r.status_code == 404:
            raise NotKnown(f"Lattice doesn't know {entity}")
        r.raise_for_status()
        return str(r.json()["id"])

    async def above(self, target: str) -> set[str]:
        async with self._http() as http:
            paths = await self._paths(http, target)
        if len(paths) >= MOST_PATHS:
            raise NotKnown(f"{target} is part of too many things to follow them all")
        return {str(step["id"]) for path in paths for step in path}

    async def site_of(self, target: str, sites: list[str]) -> str | None:
        async with self._http() as http:
            above = {step["id"] for path in await self._paths(http, target) for step in path}
            at = []
            for site in sites:
                r = await http.get("/lookup", params={"ref": f"{self.cfg.scheme}={site}"})
                r.raise_for_status()
                if above & set(r.json()["entities"]):
                    at.append(site)
        return at[0] if len(at) == 1 else None  # at two sites at once is not an answer


class LatticeNames:
    """Finds what another system calls a target, from the target's identifiers in Lattice (``ha_entity=lake/light.porch``)."""

    def __init__(self, cfg: LatticeConfig, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg
        self.transport = transport

    async def name_of(self, target: str, scheme: str, site: str) -> str:
        headers = {"Authorization": f"Bearer {self.cfg.token}"} if self.cfg.token else {}
        async with httpx.AsyncClient(headers=headers, timeout=self.cfg.timeout, transport=self.transport) as http:
            base = f"{self.cfg.url.rstrip('/')}/api/ns/{self.cfg.namespace}"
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
