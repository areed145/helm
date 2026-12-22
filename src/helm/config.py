"""Helm's configuration: the node, its policies, adapters and routes, and who is in which role."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field

from .policy import Match, Policy
from .reach import LatticeConfig
from .settings import Model, NodeConfig, load


class Route(Model):
    match: Match = Field(default_factory=Match)
    adapter: str


class Config(NodeConfig):
    policies: list[Policy] = Field(default_factory=list)
    adapters: dict[str, dict[str, Any]] = Field(default_factory=dict)
    routes: list[Route] = Field(default_factory=list)
    # person -> roles, until the shared sign-in supplies them
    roles: dict[str, list[str]] = Field(default_factory=dict)
    sweep: str = "30s"
    # asked which site a target is at, by the site_reachable interlock
    lattice: LatticeConfig | None = None


def load_config(path: str | Path | None = None, **overrides: Any) -> Config:
    return load(Config, path, **overrides)
