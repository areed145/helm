"""The site_reachable interlock: no command goes to a site nobody is hearing from (relay#102)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from helm.bus import MemoryBus
from helm.db import Database
from helm.models import CommandState
from helm.reach import LatticeConfig, LatticeSites
from helm.service import HelmService

from .conftest import calls, config

HOUSE = {"ent_PUMP": ["ent_BASEMENT", "ent_HEWIE"], "ent_PORCH": ["ent_LAKE"], "ent_LOST": []}
SITES = {"site=hewie": ["ent_HEWIE"], "site=lake": ["ent_LAKE"]}


def lattice(req: httpx.Request) -> httpx.Response:
    base = "/api/ns/house"
    if req.url.path == f"{base}/lookup":
        return httpx.Response(200, json={"entities": SITES.get(req.url.params["ref"], [])})
    target = req.url.path.removeprefix(f"{base}/entities/").removesuffix("/path")
    if target not in HOUSE:
        return httpx.Response(404, json={"error": "unknown entity"})
    return httpx.Response(200, json={"id": target, "paths": [[{"id": i} for i in [*reversed(HOUSE[target]), target]]]})


def heard(hewie: str) -> list[dict[str, Any]]:
    return [{"site": "hewie", "status": hewie, "last_seen": None if hewie == "unknown" else "2026-12-21T00:40:00+00:00"},
            {"site": "lake", "status": "online", "last_seen": "2026-12-21T00:41:00+00:00"}]


def service(hewie: str = "online", approvals: int = 0, handler: Any = lattice, **lock: Any) -> HelmService:
    bus = MemoryBus("helm", "lake")
    bus.site_status = heard(hewie)
    policy = {"name": "switches", "approvals": approvals, "interlocks": [{"type": "site_reachable", **lock}]}
    finder = LatticeSites(LatticeConfig(url="http://lattice", namespace="house"), httpx.MockTransport(handler))
    return HelmService(config(policies=[policy]), Database("memory"), bus, finder=finder)


async def ask(svc: HelmService, target: str = "ent_PUMP") -> tuple[CommandState, list[str]]:
    c = await svc.request(target, "switch.turn_on", requested_by="adam")
    return c.state, c.reasons


async def test_a_command_runs_only_at_a_site_that_is_heard() -> None:
    assert (await ask(service("online")))[0] is CommandState.SUCCEEDED
    quiet = service("quiet")
    assert await ask(quiet) == (CommandState.BLOCKED, ["site hewie is not reachable: last heard 2026-12-21T00:40:00+00:00"])
    assert calls(quiet) == []
    assert (await ask(service("unknown")))[1] == ["site hewie is not reachable: never heard from"]
    # Helm's own site needs no link, whatever is said of the others.
    assert (await ask(quiet, "ent_PORCH"))[0] is CommandState.SUCCEEDED


async def test_it_is_checked_again_before_the_command_runs() -> None:
    svc = service("online", approvals=1)
    c = await svc.request("ent_PUMP", "switch.turn_on", requested_by="adam")
    assert c.state is CommandState.PENDING
    assert isinstance(svc.bus, MemoryBus)
    svc.bus.site_status = heard("quiet")  # the link drops while it waits for approval
    c = await svc.approve(c.id, "bea")
    assert c.state is CommandState.BLOCKED and "not reachable" in c.reasons[0]
    assert calls(svc) == []


async def test_not_knowing_blocks() -> None:
    assert (await ask(service(), "ent_LOST"))[1] == ["can't tell which site ent_LOST is at"]

    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=req)

    [why] = (await ask(service(handler=down)))[1]
    assert why == "can't tell which site ent_PUMP is at: Lattice did not answer (ConnectError)"

    svc = service(site="hewie")

    async def silent() -> list[dict[str, Any]]:
        raise TimeoutError

    svc.bus.sites = silent  # type: ignore[method-assign]
    [why] = (await ask(svc))[1]
    assert why == "can't tell which sites are reachable: Relay did not answer (TimeoutError)"


async def test_the_site_can_be_named_in_the_policy() -> None:
    def never(req: httpx.Request) -> httpx.Response:
        raise AssertionError("Lattice was asked")

    assert (await ask(service("online", handler=never, site="hewie")))[0] is CommandState.SUCCEEDED
    assert (await ask(service("quiet", handler=never, site="hewie")))[0] is CommandState.BLOCKED
    assert (await ask(service("quiet", handler=never, site="lake")))[0] is CommandState.SUCCEEDED
    assert (await ask(service("quiet", handler=never, site="barn")))[1] == ["site barn is not one Relay listens for"]


def test_it_needs_a_way_to_know_the_site() -> None:
    with pytest.raises(ValueError, match="needs a site, or lattice"):
        HelmService(config(policies=[{"name": "p", "interlocks": [{"type": "site_reachable"}]}]), Database("memory"),
                    MemoryBus("helm", "lake"))
