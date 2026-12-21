"""Helm's configuration: the node, its policies, adapters and routes, and who is in which role."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field

from .policy import Match, Policy
from .settings import Model, NodeConfig, load
from .state import StateConfig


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
    # Relay subjects whose state events feed the "state" interlock
    state: StateConfig = Field(default_factory=StateConfig)


def load_config(path: str | Path | None = None, **overrides: Any) -> Config:
    return load(Config, path, **overrides)
