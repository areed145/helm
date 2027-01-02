"""Policies: which commands are allowed, how many approvals they need, and the limits and interlocks they must pass.

The first policy whose ``match`` fits a command decides. A command no policy matches is blocked: Helm refuses by
default. Everything here is configuration. What a site's setup adds is only about targets at that site.

    policies:
      - name: locks
        match: {action: "lock.*"}
        approvals: 1
        approvers: [owners]
        interlocks: [{type: window, start: "07:00", end: "22:00"}]
      - name: thermostat
        match: {action: "climate.set_temperature"}
        limits: {temperature: {min: 15, max: 26}}
        max_per_hour: 6
      - name: lights
        match: {action: "light.*"}
        limits: {brightness_pct: {}}     # any value; a param that isn't named here is refused
      - name: fans
        match: {action: "fan.start"}
        approvers: [owners]
        restart: {ordinary_after: [fan.stop], fed_by: [powered_by]}   # two people to start it again, unless it was just stopped
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, time
from fnmatch import fnmatchcase
from math import isfinite
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from .bus import Bus
from .models import Command, Param
from .plugins import load
from .reach import SiteFinder, SiteReachable
from .settings import parse_duration


class Match(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = "*"
    target: str = "*"
    site: str | None = Field(None, description="Only targets at this site. What a site's setup adds always has its own")
    _apart: frozenset[str] = PrivateAttr(default=frozenset())  # sites of other projects, which this is never about

    def apart_from(self, sites: frozenset[str]) -> Match:
        """The same match, but for no target at these sites. One that names its site has said which it is about."""
        out = self.model_copy()
        out._apart = frozenset() if self.site is not None else sites
        return out

    def about(self, site: str) -> bool:
        """Whether this can be about a target at a site."""
        return self.site in (None, site) and site not in self._apart

    def fits(self, cmd: Command) -> bool:
        """Whether this is about a command. One whose site isn't known fits too: see ``first``."""
        return (any(fnmatchcase(name, self.action) for name in cmd.names) and fnmatchcase(cmd.target, self.target)
                and (cmd.site is None or self.about(cmd.site)))

    def unsure(self, cmd: Command) -> bool:
        return self.site is not None and cmd.site is None


class Matched(Protocol):
    @property
    def match(self) -> Match: ...


M = TypeVar("M", bound=Matched)


def first(rules: Sequence[M], cmd: Command) -> tuple[M | None, bool]:
    """The first rule that fits a command, and whether that can't be told because its target's site isn't known. Then no later
    one may decide instead: it could be looser than the one that should have."""
    for rule in rules:
        if rule.match.fits(cmd):
            return (None, True) if rule.match.unsure(cmd) else (rule, False)
    return None, False


def roles_at(have: Iterable[str], site: str | None) -> set[str]:
    """The roles someone has at a site: those that count everywhere, and ``owner@hewie`` as ``owner`` at hewie."""
    held = set(have)
    return held | {r.removesuffix(f"@{site}") for r in held if site and r.endswith(f"@{site}")}


class Limit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: float | None = None
    max: float | None = None
    allowed: list[Any] | None = None
    required: bool = False

    def says(self) -> str:
        """What a value may be: ``15 to 26``, ``at least 5``, ``one of low, high``. Empty when it may be anything."""
        out = [f"one of {', '.join(map(str, self.allowed))}"] if self.allowed is not None else []
        if self.min is not None and self.max is not None:
            out.append(f"{self.min:.10g} to {self.max:.10g}")
        elif self.min is not None or self.max is not None:
            out.append(f"at least {self.min:.10g}" if self.min is not None else f"at most {self.max:.10g}")
        return ", ".join(out)

    def wrong(self, name: str, v: Any) -> list[str]:
        """Why a param may not have this value."""
        out = []
        if self.allowed is not None and v not in self.allowed:
            out.append(f"{name}={v!r} is not one of {self.allowed}")
        if self.min is not None or self.max is not None:
            if not isinstance(v, int | float) or isinstance(v, bool) or (isinstance(v, float) and not isfinite(v)):
                out.append(f"{name}={v!r} is not a number")
            elif self.min is not None and v < self.min:
                out.append(f"{name}={v} is below the limit {self.min:g}")
            elif self.max is not None and v > self.max:
                out.append(f"{name}={v} is above the limit {self.max:g}")
        return out


def _number(value: Any) -> bool:
    try:
        return isfinite(float(value))
    except (TypeError, ValueError):
        return False


class Confirm(BaseModel):
    """How to see that a command took effect. ``component`` with ``value`` or ``param`` replaces what the adapter expects."""

    model_config = ConfigDict(extra="forbid")

    within: str = "30s"
    component: str | None = None
    value: Any | None = None
    param: str | None = Field(None, description="The command's param that says what the value should become")
    tolerance: float | None = Field(None, gt=0, allow_inf_nan=False, description="How far from it a number may be")

    @model_validator(mode="after")
    def _whole(self) -> Confirm:
        parse_duration(self.within)
        if self.value is not None and self.param is not None:
            raise ValueError("confirm takes value or param, not both")
        if (self.component is None) != (self.value is None and self.param is None):
            raise ValueError("confirm needs component and value or param together, or neither")
        if self.tolerance is not None and self.value is not None and not _number(self.value):
            raise ValueError(f"confirm.tolerance is for a number, and confirm.value is {self.value!r}")
        if isinstance(self.value, bool):  # YAML reads a bare on as true, and nothing would ever match it
            raise ValueError("confirm.value is true or false: put on, off, yes or no in quotes")
        return self


class Restart(BaseModel):
    """What it takes to start equipment again, as before a lock and its tag come off (areed145/relay#866)."""

    model_config = ConfigDict(extra="forbid")

    checks: dict[str, str] = Field(
        default_factory=lambda: {"clear": "Everybody is clear of it", "cause": "Why it stopped is known and dealt with"},
        description="What whoever asks and whoever approves each have to have checked, by id, in words")
    ordinary_after: list[str] = Field(default_factory=list, description="Actions that stop it on purpose. Soon after one that "
                                                                        "was seen to work, with no hold and no case since, it is "
                                                                        "an ordinary start")
    running: list[Any] = Field(default_factory=list, description="The values that show it runs. Such a stop counts only when one "
                                                                 "of these was there before it. Needed with ordinary_after")
    ordinary_within: str = Field("1h", description="How long after such a stop that holds")
    fed_by: list[str] = Field(default_factory=list, description="Relations in Lattice from a thing to what feeds it. While "
                                                                "someone works on the thing, what feeds it isn't started either")

    @model_validator(mode="after")
    def _said(self) -> Restart:
        if not self.checks or any(not k.strip() or not v.strip() for k, v in self.checks.items()):
            raise ValueError("restart.checks needs at least one check, each with an id and words")
        parse_duration(self.ordinary_within)
        if self.ordinary_after and not self.running:
            raise ValueError("restart.ordinary_after needs running: the values that show the equipment runs, so that stopping "
                             "what stood still already doesn't count")
        if any(v is None or v == "" for v in self.running):
            raise ValueError("restart.running has an empty value")
        if any(isinstance(v, bool) for v in self.running):  # as in confirm: YAML reads a bare on as true
            raise ValueError("restart.running has true or false: put on, off, yes or no in quotes")
        if bad := [r for r in self.fed_by if not r.strip() or "," in r]:
            raise ValueError(f"restart.fed_by lists relations by name: {bad}")
        return self

    def ordinary(self, cmd: Command) -> bool:
        """Whether a start right after this command is an ordinary one."""
        return any(fnmatchcase(name, p) for name in cmd.names for p in self.ordinary_after)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    match: Match = Field(default_factory=Match)
    approvals: int = Field(0, ge=0)
    approvers: list[str] = Field(default_factory=list)
    own_approval: list[str] = Field(default_factory=list, description="Targets where the requester's own approval counts")
    limits: dict[str, Limit] = Field(default_factory=dict, description="The params a command may have, and what each may be")
    interlocks: list[dict[str, Any]] = Field(default_factory=list)
    max_per_hour: int | None = Field(None, ge=1)
    expires: str = "1h"
    confirm: Confirm | Literal[False] = Field(default_factory=Confirm)
    restart: Restart | None = Field(None, description="What it takes to start the equipment again; nothing more when left out")

    @model_validator(mode="after")
    def _own(self) -> Policy:
        """One device at a time, and for someone the policy names, so nobody opens a whole house with one line."""
        if self.own_approval and not (self.approvals and self.approvers):
            raise ValueError("own_approval needs approvals and approvers: the roles whose own approval counts")
        if broad := [t for t in self.own_approval if not t.strip() or any(x in t for x in "*?[")]:
            raise ValueError(f"own_approval lists targets one by one, not patterns: {broad}")
        if self.confirm and (p := self.confirm.param) and not (p in self.limits and self.limits[p].required):
            raise ValueError(f"confirm.param {p!r} has to be under limits with required: true, so that every command has it")
        return self


class Interlock(Protocol):
    """A condition that must hold when a command is requested and again just before it runs."""

    async def check(self, cmd: Command, at: datetime) -> str | None:
        """``None`` if the command may proceed, else the reason it may not."""
        ...


class Window:
    """Allow commands only between ``start`` and ``end`` (local wall-clock ``HH:MM``; wraps past midnight)."""

    def __init__(self, start: str, end: str) -> None:
        self.start, self.end = time.fromisoformat(start), time.fromisoformat(end)

    def says(self) -> str:
        return f"it is between {self.start:%H:%M} and {self.end:%H:%M}"

    async def check(self, cmd: Command, at: datetime) -> str | None:
        t = at.astimezone().time()
        inside = self.start <= t < self.end if self.start <= self.end else (t >= self.start or t < self.end)
        return None if inside else f"outside the allowed window {self.start:%H:%M}-{self.end:%H:%M}"


class Lockout:
    """Refuse every matching command, with a reason: a maintenance lockout, a site that is unattended."""

    def __init__(self, reason: str = "locked out") -> None:
        self.reason = reason

    async def check(self, cmd: Command, at: datetime) -> str | None:
        return self.reason


def build_interlock(raw: dict[str, Any], bus: Bus | None = None, finder: SiteFinder | None = None) -> Interlock:
    opts = {k: v for k, v in raw.items() if k != "type"}
    kind = raw.get("type", "")
    if kind == "window":
        return Window(**opts)
    if kind == "lockout":
        return Lockout(**opts)
    if kind == "site_reachable":
        if bus is None:
            raise ValueError("the site_reachable interlock needs the node's connection to Relay")
        return SiteReachable(bus, finder, **opts)
    cls = load("helm.interlocks", kind)
    il: Interlock = cls(**opts)
    return il


def check_limits(policy: Policy, params: dict[str, Any]) -> list[str]:
    """Why these params may not be sent. A param the policy doesn't name is refused, whatever it is: it can change what the
    command acts on, or get around the limit on another."""
    out = [f"the policy doesn't list {name} under limits, so it can't be sent" for name in params if name not in policy.limits]
    for name, lim in policy.limits.items():  # NaN is neither below a min nor above a max, so it is refused as no number
        if name not in params:
            if lim.required:
                out.append(f"{name} is required")
            continue
        out += lim.wrong(name, params[name])
    return out


def narrow(policy: Policy, params: list[Param]) -> tuple[list[Param], list[str]]:
    """The values an action needs, each within what the policy allows, and why it can't be asked for as it is."""
    names = {p.name for p in params}
    why = [f"the policy doesn't list {p.name} under limits, so it can't be sent" for p in params if p.name not in policy.limits]
    why += [f"{name} is required" for name, lim in policy.limits.items() if lim.required and name not in names]
    out = []
    for p in params:
        lim = policy.limits.get(p.name) or Limit()
        lows, highs = [x for x in (p.min, lim.min) if x is not None], [x for x in (p.max, lim.max) if x is not None]
        p = p.model_copy(update={"min": max(lows, default=None), "max": min(highs, default=None), "allowed": lim.allowed})
        if p.min is not None and p.max is not None and p.min > p.max:
            why.append(f"the policy allows no {p.name} that it can be set to")
        out.append(p)
    return out, why


def says(raw: dict[str, Any], il: Interlock) -> str:
    """What an interlock looks at, in its own words when it has any (``says()``), else its type."""
    words = getattr(il, "says", None)
    return str(words()) if callable(words) else str(raw.get("type", "")).replace("_", " ")


class Policies:
    def __init__(self, policies: list[Policy], bus: Bus | None = None, finder: SiteFinder | None = None) -> None:
        names = [p.name for p in policies]
        if len(names) != len(set(names)):
            raise ValueError("policy names must be unique")
        self.policies = policies
        self._interlocks = {p.name: [build_interlock(i, bus, finder) for i in p.interlocks] for p in policies}

    def find(self, cmd: Command) -> Policy | None:
        return first(self.policies, cmd)[0]

    async def checks(self, policy: Policy, cmd: Command, at: datetime, limited: bool = True) -> list[str]:
        """Every reason the command may not run now: its limits, then its interlocks. ``limited`` is false for one that still
        needs its values."""
        out = check_limits(policy, cmd.params) if limited else []
        for il in self._interlocks[policy.name]:
            if (why := await il.check(cmd, at)) is not None:
                out.append(why)
        return out

    def looks_at(self, policy: Policy, cmd: Command) -> list[str]:
        """What ``checks`` and the rate limit go by for this command, each in a few words."""
        out = [f"{name} is {words}" for name, lim in policy.limits.items() if name in cmd.params and (words := lim.says())]
        if policy.max_per_hour is not None:
            out.append(f"at most {policy.max_per_hour} an hour")
        return out + [says(raw, il) for raw, il in zip(policy.interlocks, self._interlocks[policy.name], strict=True)]
