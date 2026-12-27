"""The catalog: the actions each Lattice interface has, so ``lockable.lock`` means the same whatever the lock is.

Lattice says which interfaces a thing has and names their verbs. The catalog says what such a verb takes, what must be so
first, what shows that it worked, and which of an adapter's actions carries it out.

    catalog:
      lockable:
        label: Can be locked
        actions:
          lock:
            label: Lock
            needs: [{signal: locked, is: [unlocked, locked]}]    # not while it is jammed
            confirm: {signal: locked, value: locked}
            calls: [{action: lock.lock}]
      switchable:
        actions:
          turn_on:
            params: {brightness_pct: {type: number, min: 1, max: 100, unit: "%", required: false}}
            confirm: {signal: power, value: "on"}
            calls:                                               # the first whose ``where`` fits the thing's attributes
              - {action: light.turn_on, where: {domain: [light]}}
              - {action: switch.turn_on, where: {domain: [switch]}}

A policy or a route fits a catalog action by its own name or by that of its call, so ``lock.*`` still decides for a lock. What
the catalog asks is checked when a command is requested and again just before it runs, like everything else.
"""

from __future__ import annotations

import re
from math import isfinite
from typing import Any, Literal, Protocol
from urllib.parse import quote

import httpx
from pydantic import BaseModel, Field, field_validator, model_validator

from .adapters import NotKnown
from .policy import Limit
from .reach import LatticeConfig, Projects
from .settings import Model

NAME = re.compile(r"[a-z0-9][a-z0-9_]*")


def _text(v: Any) -> Any:
    if isinstance(v, bool):  # YAML reads a bare on as true, and no signal ever says that
        raise ValueError("a signal's value is true or false: put on, off, yes or no in quotes")
    return v


def _or(values: list[Any]) -> str:
    said = [str(v) for v in values]
    return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} or {said[-1]}"


class CatalogParam(Model):
    """A value an action takes, sent to the adapter under the same name."""

    type: Literal["number", "integer", "text", "boolean"]
    label: str = ""
    unit: str | None = None
    min: float | None = Field(None, allow_inf_nan=False)
    max: float | None = Field(None, allow_inf_nan=False)
    allowed: list[Any] | None = Field(None, min_length=1)
    required: bool = True

    @model_validator(mode="after")
    def _whole(self) -> CatalogParam:
        if (self.min is not None or self.max is not None) and self.type not in ("number", "integer"):
            raise ValueError(f"min and max are for a number, and this is {self.type}")
        if self.min is not None and self.max is not None and self.min > self.max:
            raise ValueError("min is above max")
        if wrong := [v for v in self.allowed or [] if self.wrong(v)]:
            raise ValueError(f"allowed has {wrong[0]!r}, which it can't be")
        return self

    def wrong(self, v: Any) -> str | None:
        """Why this can't be a value of its, if it can't."""
        number = isinstance(v, int | float) and not isinstance(v, bool)
        fits = {"number": number and (isinstance(v, int) or isfinite(v)), "integer": number and isinstance(v, int),
                "text": isinstance(v, str), "boolean": isinstance(v, bool)}[self.type]
        if not fits:
            return f"is not {'an' if self.type == 'integer' else 'a'} {self.type}" if self.type != "text" else "is not text"
        if self.min is not None and v < self.min:
            return f"is below {self.min:.10g}, the least it takes"
        if self.max is not None and v > self.max:
            return f"is above {self.max:.10g}, the most it takes"
        if self.allowed is not None and v not in self.allowed:
            return f"is not {_or(self.allowed)}"
        return None


class Need(Model):
    """A precondition: what one of the interface's signals has to say first."""

    signal: str
    is_: list[Any] = Field(alias="is", min_length=1)

    _quoted = field_validator("is_")(lambda v: [_text(x) for x in v])


class Effect(Model):
    """What shows that the action worked: a signal of the interface, at ``value`` or at what ``param`` was given."""

    signal: str
    value: Any | None = None
    param: str | None = None
    tolerance: float | None = Field(None, gt=0, allow_inf_nan=False)

    _quoted = field_validator("value")(_text)

    @model_validator(mode="after")
    def _one(self) -> Effect:
        if (self.value is None) == (self.param is None):
            raise ValueError("confirm takes a value or a param, one of the two")
        return self


class Call(Model):
    """The adapter's action that carries it out, for things whose attributes fit ``where``."""

    action: str
    where: dict[str, list[Any]] = Field(default_factory=dict)

    def fits(self, attributes: dict[str, Any]) -> bool:
        return all(attributes.get(name) in values for name, values in self.where.items())


class CatalogAction(Model):
    label: str = ""
    description: str = ""
    params: dict[str, CatalogParam] = Field(default_factory=dict)
    needs: list[Need] = Field(default_factory=list)
    confirm: Effect | None = None
    calls: list[Call] = Field(min_length=1)

    @model_validator(mode="after")
    def _whole(self) -> CatalogAction:
        if self.confirm and (p := self.confirm.param) and not (p in self.params and self.params[p].required):
            raise ValueError(f"confirm.param {p!r} has to be one of its params, and required")
        return self

    def misfits(self, params: dict[str, Any]) -> list[str]:
        """Why it can't be asked for with these values."""
        out = [f"it takes no {name}" + (f", only {' and '.join(self.params)}" if self.params else "")
               for name in params if name not in self.params]
        for name, spec in self.params.items():
            if name not in params:
                out += [f"{name} is required"] if spec.required else []
            elif why := spec.wrong(params[name]):
                out.append(f"{name}={params[name]!r} {why}")
        return out


def both(spec: CatalogParam, lim: Limit) -> tuple[bool, list[Any] | None]:
    """Whether there is a value that the catalog and a policy's limit both allow, and which, if either lists them."""
    either = lim.allowed if spec.allowed is None else spec.allowed
    if either is not None:
        fit = [v for v in either if not spec.wrong(v) and not lim.wrong("", v)]
        return bool(fit), fit
    lows, highs = [x for x in (spec.min, lim.min) if x is not None], [x for x in (spec.max, lim.max) if x is not None]
    return not (lows and highs and max(lows) > min(highs)), None


class CatalogInterface(Model):
    label: str = ""
    actions: dict[str, CatalogAction] = Field(min_length=1)


class Target(BaseModel):
    """What Lattice says of a target that the catalog goes by."""

    id: str
    name: str = ""
    interfaces: list[str] = Field(default_factory=list)
    attributes: dict[str, Any] = Field(default_factory=dict)
    signals: dict[str, dict[str, list[dict[str, Any]]]] = Field(default_factory=dict)

    def gives(self, interface: str, signal: str) -> str | None:
        """The one thing that gives a signal: this one, or a reading of it. None when there is none, or more than one."""
        by = self.signals.get(interface, {}).get(signal, [])
        return str(by[0]["id"]) if len(by) == 1 else None


class TargetFinder(Protocol):
    async def look_up(self, target: str) -> Target:
        """What a target is now. Raise ``CatalogError`` saying why when that isn't known for sure."""
        ...


class CatalogError(Exception):
    """Why the catalog has no such action for a target."""


class LatticeTargets:
    """Asks Lattice each time: what a thing is can change, so nothing is cached."""

    def __init__(self, cfg: LatticeConfig, transport: httpx.AsyncBaseTransport | None = None,
                 projects: Projects | None = None) -> None:
        self.cfg = cfg
        self.projects = projects or Projects(cfg.namespace)
        self.transport = transport

    async def look_up(self, target: str) -> Target:
        headers = {"Authorization": f"Bearer {self.cfg.token}"} if self.cfg.token else {}
        root = self.cfg.url.rstrip("/")
        try:
            async with httpx.AsyncClient(headers=headers, timeout=self.cfg.timeout, transport=self.transport) as http:
                ns = await self.projects.of_target(http, root, target)
                r = await http.get(f"{root}/api/ns/{ns}/entities/{quote(target, safe='')}")
            if r.status_code == 404:
                raise CatalogError(f"Lattice doesn't know {target}")
            r.raise_for_status()
            got = Target.model_validate(r.json())
        except NotKnown as e:
            raise CatalogError(str(e)) from e
        except (httpx.HTTPError, ValueError) as e:
            raise CatalogError(f"can't tell what {target} can do: Lattice did not answer ({type(e).__name__})") from e
        if got.id != target:  # merged: a policy that names the id it has now would not have been asked
            raise CatalogError(f"{target} is {got.id} in Lattice now, so ask for that")
        return got


class Catalog:
    def __init__(self, interfaces: dict[str, CatalogInterface]) -> None:
        self.interfaces = interfaces

    def covers(self, action: str) -> bool:
        """Whether an action is the catalog's to say, also one that it doesn't have: ``lockable.open``."""
        return action.partition(".")[0] in self.interfaces

    def find(self, action: str) -> CatalogAction:
        name, _, verb = action.partition(".")
        actions = self.interfaces[name].actions
        if verb not in actions:
            raise CatalogError(f"{name} has no action {verb!r}: it has {' and '.join(actions)}")
        return actions[verb]

    def needs(self, call: str) -> bool:
        """Whether something has to be so before one of the adapter's actions, when it is asked for by a name from here."""
        return any(act.needs and any(c.action == call for c in act.calls)
                   for spec in self.interfaces.values() for act in spec.actions.values())

    def call(self, action: str, thing: Target) -> str:
        """The adapter's action that carries this one out on a thing."""
        name = action.partition(".")[0]
        found, who = self.find(action), thing.name or thing.id
        if name not in thing.interfaces:
            has = f"it is {' and '.join(thing.interfaces)}" if thing.interfaces else "it has no interface"
            raise CatalogError(f"{who} is not {name} in Lattice, so {action} is not for it: {has}")
        for call in found.calls:
            if call.fits(thing.attributes):
                return call.action
        by = dict.fromkeys(a for c in found.calls for a in c.where)
        has = " and ".join(f"its {a} is {thing.attributes.get(a, 'not given')}" for a in by)
        raise CatalogError(f"the catalog has no call for {action} on {who}: {has}")


def check(catalog: dict[str, CatalogInterface], lattice: bool) -> None:
    """Refuse a catalog that can't be told apart from the adapters' own actions, or that has nobody to ask."""
    if catalog and not lattice:
        raise ValueError("a catalog needs lattice in the config, to ask which interfaces a target has")
    called = {c.action: f"{i}.{a}" for i, spec in catalog.items() for a, act in spec.actions.items() for c in act.calls}
    for name, spec in catalog.items():
        if wrong := [n for n in (name, *spec.actions) if not NAME.fullmatch(n)]:
            raise ValueError(f"catalog: {wrong[0]!r} must be lowercase letters, digits or '_'")
    for action, by in called.items():
        if action.partition(".")[0] in catalog:  # asking for the one would be taken for the other
            raise ValueError(f"catalog: {by} calls {action}, and {action.partition('.')[0]} is an interface here")
