from __future__ import annotations

from typing import Any

import pytest
from relay import Envelope

from helm.adapters import LogAdapter
from helm.bus import MemoryBus, own_registry
from helm.config import Config
from helm.db import Database
from helm.service import HelmService

POLICIES: list[dict[str, Any]] = [
    {"name": "locks", "match": {"action": "lock.*"}, "approvals": 2, "approvers": ["owners"], "limits": {"code": {}}},
    {"name": "thermostat", "match": {"action": "climate.*"}, "limits": {"temperature": {"min": 15, "max": 26}},
     "max_per_hour": 2},
    {"name": "lockout", "match": {"action": "valve.*"}, "interlocks": [{"type": "lockout", "reason": "plant in maintenance"}]},
    {"name": "lights", "match": {"action": "light.*"}, "limits": {"brightness_pct": {}}},
]


def config(**kw: Any) -> Config:
    raw: dict[str, Any] = {"site": "lake", "roles": {"adam": ["owners"], "bea": ["owners"], "cal": []},
                           "adapters": {"house": {"type": "log"}}, "routes": [{"adapter": "house"}],
                           "policies": POLICIES}
    raw.update(kw)
    return Config.model_validate(raw)


@pytest.fixture(autouse=True)
def kinds_fit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every event any test publishes has a kind in the file Helm ships, and fits its schema."""
    registry, deliver = own_registry(), MemoryBus.deliver

    async def checked(self: MemoryBus, env: Envelope) -> None:
        if env.source.service == "helm":
            registry.check(env)
        await deliver(self, env)

    monkeypatch.setattr(MemoryBus, "deliver", checked)


@pytest.fixture
def svc() -> HelmService:
    return HelmService(config(), Database("memory"), MemoryBus("helm", "lake"))


def calls(svc: HelmService) -> list[dict[str, Any]]:
    a = svc.adapters["house"]
    assert isinstance(a, LogAdapter)
    return a.calls
