"""Which piece of equipment a Lattice id means, for one adapter.

Commands target Lattice ids; an adapter needs the equipment's own name (a Home Assistant ``entity_id``, an OPC UA
node). An adapter's ``entities:`` option says how to get from one to the other, either as a fixed map in the config
or by asking Lattice, the way Relay's bridges resolve ids in the other direction::

    entities: {lt-officelight: light.office, lt-frontlock: lock.front_door}
    entities: {lattice: "http://lattice:8095", namespace: home, scheme: ha_entity, token_env: LATTICE_TOKEN}

With Lattice, Helm reads ``GET <lattice>/api/ns/<namespace>/entities/<id>`` and takes the ``<scheme>`` identifier of
its records (or, with ``source:``, the keys of its records from that source). Exactly one value must come back: an id
Lattice doesn't know, or one that names two pieces of equipment, is refused rather than guessed.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Protocol

import httpx

log = logging.getLogger("helm.entities")


class EntityError(LookupError):
    """A Lattice id with no single piece of equipment behind it."""


class EntityMap(Protocol):
    async def __call__(self, target: str) -> str:
        """The equipment's own name for ``target``. Raise ``EntityError`` if there isn't exactly one."""
        ...


class StaticMap:
    """A fixed map from Lattice ids to equipment names, written by hand in the config."""

    def __init__(self, mapping: dict[str, str]) -> None:
        self.mapping = {str(k): str(v) for k, v in mapping.items()}

    async def __call__(self, target: str) -> str:
        if target not in self.mapping:
            raise EntityError(f"{target} is not in the adapter's entities map")
        return self.mapping[target]


class LatticeMap:
    """Ask Lattice which equipment name an entity carries under ``scheme`` (or as a record key of ``source``).

    Answers are cached for ``ttl`` seconds. When Lattice can't be reached, an answer it gave earlier is used even if
    it is older than ``ttl`` (identity rarely changes, and the command still passes every policy check); with no
    earlier answer the command is refused.
    """

    def __init__(self, lattice: str, namespace: str, scheme: str | None = None, *, source: str | None = None,
                 token: str | None = None, token_env: str | None = None, ttl: float = 600.0, timeout: float = 5.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not scheme and not source:
            raise ValueError("entities: a Lattice map needs 'scheme' (an identifier) or 'source' (record keys)")
        self.base = f"{lattice.rstrip('/')}/api/ns/{namespace}"
        self.scheme = scheme
        self.source = source
        self.ttl = ttl
        self.timeout = timeout
        self.transport = transport
        token = os.environ.get(token_env, "") if token_env else token
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._cache: dict[str, tuple[float, str]] = {}

    def names(self, entity: dict[str, Any]) -> list[str]:
        """Every equipment name the entity's records carry, without repeats, in record order."""
        out: list[str] = []
        for rec in entity.get("members", []):
            found: list[Any] = []
            if self.scheme:
                v = (rec.get("identifiers") or {}).get(self.scheme)
                found += v if isinstance(v, list) else [v] if v is not None else []
            if self.source and rec.get("source") == self.source and rec.get("key"):
                found.append(rec["key"])
            out += [str(x) for x in found if str(x) not in out]
        return out

    async def __call__(self, target: str) -> str:
        hit = self._cache.get(target)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        try:
            async with httpx.AsyncClient(headers=self.headers, timeout=self.timeout, transport=self.transport) as http:
                r = await http.get(f"{self.base}/entities/{target}")
        except httpx.HTTPError as e:
            if hit:
                log.warning("lattice unreachable (%s); using the last answer for %s", e, target)
                return hit[1]
            raise EntityError(f"Lattice could not be reached to look up {target}: {e}") from e
        if r.status_code == 404:
            raise EntityError(f"Lattice has no entity {target}")
        if r.status_code >= 400:
            if hit:
                return hit[1]
            raise EntityError(f"Lattice answered {r.status_code} for {target}: {r.text[:200]}")
        names = self.names(r.json())
        what = f"'{self.scheme}' identifier" if self.scheme else f"record from '{self.source}'"
        if not names:
            raise EntityError(f"Lattice entity {target} has no {what}")
        if len(names) > 1:
            raise EntityError(f"Lattice entity {target} has more than one {what} ({', '.join(names)}); refusing to guess")
        self._cache[target] = (time.monotonic() + self.ttl, names[0])
        return names[0]


def entity_map(spec: dict[str, Any] | EntityMap | None) -> EntityMap:
    """Build the map an adapter's ``entities:`` option describes. A plain mapping is a fixed map."""
    if spec is None:
        return StaticMap({})
    if not isinstance(spec, dict):
        return spec
    if "lattice" in spec:
        opts = {k: v for k, v in spec.items() if k != "lattice"}
        return LatticeMap(str(spec["lattice"]), **opts)
    if "map" in spec:
        return StaticMap(spec["map"])
    return StaticMap(spec)
