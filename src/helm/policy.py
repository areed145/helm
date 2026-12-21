"""Policies: which commands are allowed, how many approvals they need, and the limits and interlocks they must pass.

The first policy whose ``match`` fits a command decides. A command no policy matches is blocked: Helm refuses by
default. Everything here is configuration.

    policies:
      - name: locks
        match: {action: "lock.*"}
        approvals: 1
        approvers: [owners]
        interlocks:
          - {type: window, start: "07:00", end: "22:00"}
          - {type: state, entity: binary_sensor.front_door, is: "off", why: "the front door is open"}
      - name: thermostat
        match: {action: "climate.set_temperature"}
        limits: {temperature: {min: 15, max: 26}}
        max_per_hour: 6
      - name: lights
        match: {action: "light.*"}
"""

from __future__ import annotations

import inspect
from datetime import datetime, time
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

from .models import Command
from .plugins import load
from .settings import parse_duration

if TYPE_CHECKING:
    from .state import StateStore


class Match(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str = "*"
    target: str = "*"

    def fits(self, cmd: Command) -> bool:
        return fnmatchcase(cmd.action, self.action) and fnmatchcase(cmd.target, self.target)


class Limit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min: float | None = None
    max: float | None = None
    allowed: list[Any] | None = None
    required: bool = False


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    match: Match = Field(default_factory=Match)
    approvals: int = Field(0, ge=0)
    approvers: list[str] = Field(default_factory=list)
    limits: dict[str, Limit] = Field(default_factory=dict)
    interlocks: list[dict[str, Any]] = Field(default_factory=list)
    max_per_hour: int | None = Field(None, ge=1)
    expires: str = "1h"


class Interlock(Protocol):
    """A condition that must hold when a command is requested and again just before it runs."""

    async def check(self, cmd: Command, at: datetime) -> str | None:
        """``None`` if the command may proceed, else the reason it may not."""
        ...


class Window:
    """Allow commands only between ``start`` and ``end`` (local wall-clock ``HH:MM``; wraps past midnight)."""

    def __init__(self, start: str, end: str) -> None:
        self.start, self.end = time.fromisoformat(start), time.fromisoformat(end)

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


UNKNOWN = ("unavailable", "unknown")
_STATE_KEYS = {"entity", "is", "not", "above", "below", "attribute", "max_age", "why"}


def _listed(v: Any) -> list[str] | None:
    return None if v is None else [str(x) for x in (v if isinstance(v, list) else [v])]


class State:
    """Allow a command only while an entity is in a given state, as Relay last reported it.

    ``entity`` is a Lattice id or the equipment's own name, or ``$target`` (the default) for the command's own
    target. Conditions, all of which must hold: ``is`` (a value or a list), ``not`` (a value or a list), ``above`` and
    ``below`` (numbers). ``attribute`` checks one of the entity's attributes instead of its state. ``max_age`` refuses
    a state reported longer ago than that (``10m``, ``1d``). ``why`` replaces the reason given when it doesn't hold.

    A state Helm has never seen is refused, and so is ``unavailable`` or ``unknown`` unless ``is`` names it.
    """

    def __init__(self, states: StateStore | None, **opts: Any) -> None:
        if states is None:
            raise ValueError("the state interlock needs Helm's state store")
        if extra := set(opts) - _STATE_KEYS:
            raise ValueError(f"state interlock: unknown option(s) {sorted(extra)}; use {sorted(_STATE_KEYS)}")
        self.states = states
        self.entity = str(opts.get("entity", "$target"))
        self.is_ = _listed(opts.get("is"))
        self.not_ = _listed(opts.get("not"))
        self.above: float | None = opts.get("above")
        self.below: float | None = opts.get("below")
        self.attribute: str | None = opts.get("attribute")
        self.max_age = parse_duration(opts["max_age"]) if opts.get("max_age") is not None else None
        self.why: str | None = opts.get("why")
        if self.is_ is None and self.not_ is None and self.above is None and self.below is None:
            raise ValueError("state interlock: give at least one of is, not, above or below")

    def _fails(self, value: Any) -> str | None:
        if value is None:
            return "is not known"
        text = str(value)
        if self.is_ is not None and text not in self.is_:
            return f"needs {' or '.join(self.is_)}"
        if text in UNKNOWN and (self.is_ is None or text not in self.is_):
            return "is not known"
        if self.not_ is not None and text in self.not_:
            return f"must not be {text}"
        if self.above is not None or self.below is not None:
            try:
                n = float(value)
            except (TypeError, ValueError):
                return "is not a number"
            if self.above is not None and not n > self.above:
                return f"must be above {self.above:g}"
            if self.below is not None and not n < self.below:
                return f"must be below {self.below:g}"
        return None

    async def check(self, cmd: Command, at: datetime) -> str | None:
        key = cmd.target if self.entity == "$target" else self.entity
        what = f"{key}'s {self.attribute}" if self.attribute else key
        s = self.states.get(key)
        if s is None:
            return self.why or f"the state of {key} is unknown: Relay has not reported it"
        if self.max_age is not None and at - s.at > self.max_age:
            return self.why or f"the state of {key} is stale: last reported {s.at:%Y-%m-%d %H:%M} UTC"
        value = s.attributes.get(self.attribute) if self.attribute else s.state
        if (fails := self._fails(value)) is None:
            return None
        return self.why or f"{what} is {value!r} and {fails}"


def build_interlock(raw: dict[str, Any], states: StateStore | None = None) -> Interlock:
    """Build one interlock. A plug-in whose constructor takes ``states`` is given Helm's state store."""
    opts = {k: v for k, v in raw.items() if k != "type"}
    kind = raw.get("type", "")
    if kind == "window":
        return Window(**opts)
    if kind == "lockout":
        return Lockout(**opts)
    if kind == "state":
        return State(states, **opts)
    cls = load("helm.interlocks", kind)
    if "states" in inspect.signature(cls).parameters:
        opts["states"] = states
    il: Interlock = cls(**opts)
    return il


def check_limits(policy: Policy, params: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for name, lim in policy.limits.items():
        if name not in params:
            if lim.required:
                out.append(f"{name} is required")
            continue
        v = params[name]
        if lim.allowed is not None and v not in lim.allowed:
            out.append(f"{name}={v!r} is not one of {lim.allowed}")
        if lim.min is not None or lim.max is not None:
            if not isinstance(v, int | float) or isinstance(v, bool):
                out.append(f"{name}={v!r} is not a number")
            elif lim.min is not None and v < lim.min:
                out.append(f"{name}={v} is below the limit {lim.min:g}")
            elif lim.max is not None and v > lim.max:
                out.append(f"{name}={v} is above the limit {lim.max:g}")
    return out


class Policies:
    def __init__(self, policies: list[Policy], states: StateStore | None = None) -> None:
        names = [p.name for p in policies]
        if len(names) != len(set(names)):
            raise ValueError("policy names must be unique")
        self.policies = policies
        self._interlocks = {p.name: [build_interlock(i, states) for i in p.interlocks] for p in policies}

    def find(self, cmd: Command) -> Policy | None:
        return next((p for p in self.policies if p.match.fits(cmd)), None)

    async def checks(self, policy: Policy, cmd: Command, at: datetime) -> list[str]:
        """Every reason the command may not run now: its limits, then its interlocks."""
        out = check_limits(policy, cmd.params)
        for il in self._interlocks[policy.name]:
            if (why := await il.check(cmd, at)) is not None:
                out.append(why)
        return out
