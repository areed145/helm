"""Helm's configuration: the node, its policies, adapters and routes, and who is in which role."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field, field_validator, model_validator

from .catalog import CatalogInterface, check
from .policy import Match, Policy
from .reach import LatticeConfig
from .second_person import SecondPersonConfig
from .settings import HttpConfig, Model, NodeConfig, load
from .signin import Caller, SignInConfig


class Route(Model):
    match: Match = Field(default_factory=Match)
    adapter: str


class Http(HttpConfig):
    # services and agents, and any person without a sign-in, each with a token of its own
    callers: list[Caller] = Field(default_factory=list)

    @field_validator("callers")
    @classmethod
    def _one_each(cls, v: list[Caller]) -> list[Caller]:
        for what, seen in (("names", [c.name for c in v]), ("tokens", [c.token for c in v if c.token])):
            if len(seen) != len(set(seen)):
                raise ValueError(f"two callers have the same {what[:-1]}")
        return v


class Config(NodeConfig):
    http: Http = Field(default_factory=Http)
    # the OpenID Connect provider people sign in with; without it, names in requests are taken as given
    sign_in: SignInConfig | None = None
    policies: list[Policy] = Field(default_factory=list)
    # the policies it takes two people to loosen at a real site; nothing without it
    second_person: SecondPersonConfig = Field(default_factory=SecondPersonConfig)
    adapters: dict[str, dict[str, Any]] = Field(default_factory=dict)
    routes: list[Route] = Field(default_factory=list)
    # person -> roles, for people who don't come through sign_in
    roles: dict[str, list[str]] = Field(default_factory=dict)
    sweep: str = "30s"
    # asked which site a target is at, by the site_reachable interlock
    lattice: LatticeConfig | None = None
    # the actions each Lattice interface has: see catalog.py
    catalog: dict[str, CatalogInterface] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _practice(self) -> Config:
        for c in self.http.callers:
            if self.site in (c.exercises or ()):
                raise ValueError(f"{c.name} is for exercises, and {self.site} is this node's own site, which is real")
        return self

    @model_validator(mode="after")
    def _catalog(self) -> Config:
        check(self.catalog, self.lattice is not None)
        return self


def load_config(path: str | Path | None = None, **overrides: Any) -> Config:
    return load(Config, path, **overrides)
