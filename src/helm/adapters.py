"""Adapters: the only code that touches equipment. Each one turns a command into a call on one kind of system.

An adapter type is a plug-in in the ``helm.adapters`` entry-point group. Helm ships ``log`` (records the call and
changes nothing, for trying policies out) and ``homeassistant`` (calls a Home Assistant service). Work adapters, such
as OPC UA writes through a DMZ broker, are planned plug-ins.

    adapters:
      lake-ha: {type: homeassistant, url: "http://homeassistant.local:8123", token: "${LAKE_HA_TOKEN}",
                site: lake,                                   # each target's entity is read from Lattice
                entities: {ent_01JFRONTLOCK: lock.front_door}}  # or named here, which wins
    routes:
      - {match: {action: "light.*"}, adapter: lake-ha}
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, timedelta
from email.utils import parsedate_to_datetime
from math import isfinite, remainder
from typing import Any, Protocol

import httpx

from .confirm import SKEW
from .db import now
from .models import Command, Offer, Param
from .plugins import load
from .settings import env

log = logging.getLogger("helm.adapters")


class AdapterError(RuntimeError):
    pass


class NotKnown(Exception):
    """A target that isn't one thing in the system an adapter talks to, and why."""


class Adapter(Protocol):
    name: str

    async def dry_run(self, cmd: Command) -> dict[str, Any]:
        """What ``execute`` would do, without doing it. Raise ``AdapterError`` if it could not. With ``acts_on``, Helm
        keeps what the target was found to be on the command, for ``execute`` to compare and for who approves it. With
        ``expected``, a ``value`` or ``attributes`` and the ``ref`` or ``component`` that shows it, Helm watches Relay for it
        afterwards."""
        ...

    async def execute(self, cmd: Command) -> dict[str, Any]: ...

    # An adapter may also have ``async def offers(self, target: str) -> list[str | Offer]``: the actions that make sense for
    # a target now. One that needs no params is its name, such as ``light.turn_on``, and an ``Offer`` says which values the
    # others need. Helm then lists them for a person to ask for.
    #
    # And ``domains``, the first words of its actions, such as ``light``. An interface in the catalog can't have one of those
    # names: ``valve.open_valve`` would then be the catalog's to answer, and no longer reach the adapter.


class EntityFinder(Protocol):
    async def name_of(self, target: str, scheme: str, site: str) -> str:
        """What a system at ``site`` calls a target. Raise ``NotKnown`` saying why when that isn't known for sure."""
        ...


class LogAdapter:
    """Changes nothing. Every call is recorded in ``calls``, and the audit log shows it like any other."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.calls: list[dict[str, Any]] = []

    async def dry_run(self, cmd: Command) -> dict[str, Any]:
        return {"would": f"log {cmd.action} on {cmd.target}", "params": cmd.params}

    async def execute(self, cmd: Command) -> dict[str, Any]:
        call = {"target": cmd.target, "action": cmd.action, "params": cmd.params}
        self.calls.append(call)
        return {"logged": True}


_NAME = re.compile(r"[a-z0-9_]+")
_ENTITY = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")
# what Home Assistant takes in a service call as the things to act on
_TARGETS = ("entity_id", "device_id", "area_id", "floor_id", "label_id")


# what an entity's state is once a service took effect. A service that isn't here can't be confirmed without the policy.
_AFTER = {
    **{f"{d}.{s}": v for d in ("light", "switch", "fan", "input_boolean", "siren", "humidifier")
       for s, v in (("turn_on", "on"), ("turn_off", "off"))},
    "lock.lock": "locked", "lock.unlock": "unlocked",
    "cover.open_cover": "open", "cover.close_cover": "closed",
    "valve.open_valve": "open", "valve.close_valve": "closed",
}  # fmt: skip


# the usual domains Home Assistant has services for. An integration can add others.
_DOMAINS = frozenset("""
alarm_control_panel assist_satellite automation backup button calendar camera climate conversation counter cover date
datetime device_tracker esphome fan frontend group hassio homeassistant humidifier image input_boolean input_button
input_datetime input_number input_select input_text lawn_mower light lock logger media_player modbus mqtt notify number
persistent_notification person recorder remote rest_command scene schedule script select shell_command siren switch
system_log text time timer todo tts update vacuum valve wake_on_lan water_heater weather zha zone zwave_js
""".split())

SET_TEMPERATURE = "climate.set_temperature"
READ = 2.5  # seconds to wait for what a thermostat is set to: someone is looking at a page meanwhile
_TARGET = ("temperature", "target_temp_low", "target_temp_high")  # a thermostat's attributes, and what sets each


def _number(v: Any) -> float | None:
    try:
        return v if isinstance(v, int | float) and not isinstance(v, bool) and isfinite(v) else None
    except OverflowError:  # an int too big for a float
        return None


def _thermostat(state: Any, unit: str | None) -> Offer:
    """What a thermostat can be asked for as it is now: one temperature, or a low and a high when it both heats and cools."""
    says = state if isinstance(state, dict) else {}
    mode, has = str(says.get("state")), says.get("attributes") or {}
    now = {name: _number(has.get(name)) for name in _TARGET}
    pair = [name for name in _TARGET[1:] if now[name] is not None]
    names = pair if len(pair) == 2 and (mode == "heat_cool" or now["temperature"] is None) else [_TARGET[0]]
    if any(now[name] is None for name in names):
        return Offer(action=SET_TEMPERATURE, why_not=f"it is {mode}, so it has no temperature to set")
    return Offer(action=SET_TEMPERATURE, params=[
        Param(name=name, now=now[name], min=_number(has.get("min_temp")), max=_number(has.get("max_temp")),
              step=_number(has.get("target_temp_step")), unit=unit) for name in names])


def _misfit(offer: Offer, params: dict[str, Any]) -> str | None:
    """Why a thermostat can't take these temperatures as it is now. One that holds a low and a high would make its own pair of a
    single temperature, which may be past the policy's limits."""
    if offer.why_not is not None:
        return offer.why_not
    if "hvac_mode" in params:  # it would change the mode too, and the temperature alone would pass for proof
        return f"{SET_TEMPERATURE} sets no mode: ask for climate.set_hvac_mode"
    asked, takes = {k: v for k, v in params.items() if k in _TARGET}, {p.name: p for p in offer.params}
    if asked.keys() != takes.keys():
        return f"it takes {' and '.join(takes)} as it is now, not {' and '.join(asked) or 'nothing'}"
    for name, v in asked.items():
        low, high, step = takes[name].min, takes[name].max, takes[name].step
        if _number(v) is None:
            return f"{name} is not a number it can be set to"
        if (low is not None and v < low) or (high is not None and v > high):
            return f"{name}={v} is not something it can be set to: it takes {low} to {high}"
        if step and abs(remainder(v, step)) > 1e-6:
            return f"{name}={v} is not in steps of {step:g}"
    if len(asked) == 2 and asked["target_temp_low"] >= asked["target_temp_high"]:
        return "target_temp_low must be below target_temp_high"
    return None


def _clock(r: httpx.Response) -> dict[str, float]:
    """``clock_s``: how far ahead of Helm's the clock is that dated this answer, when that is enough to matter."""
    try:
        there = parsedate_to_datetime(r.headers["date"])
    except (KeyError, ValueError):
        return {}
    if there.tzinfo is None:
        there = there.replace(tzinfo=UTC)
    ahead = (there + timedelta(seconds=0.5) - now()).total_seconds()  # it is in whole seconds, rounded down
    if abs(ahead) <= SKEW.total_seconds():
        return {}
    log.warning("the clock at %s is %.0f s %s Helm's", r.request.url.host, abs(ahead), "ahead of" if ahead > 0 else "behind")
    return {"clock_s": round(ahead, 1)}


class HomeAssistantAdapter:
    """Calls ``POST /api/services/<domain>/<service>`` on Home Assistant. ``action`` is ``<domain>.<service>``.

    ``entities`` maps Lattice ids to Home Assistant entity ids. With ``site``, a target that isn't there is looked up in
    Lattice: its ``ha_entity`` identifier is ``<site>/<entity id>``, so a house's adapter never acts on another house's
    device. A target with no entity is refused. So are params that say what to act on: policies, approvals and the audit
    log go by the command's target.
    """

    domains = _DOMAINS

    def __init__(self, name: str, url: str, token: str, entities: dict[str, str] | None = None, timeout: float = 10.0,
                 transport: httpx.AsyncBaseTransport | None = None, site: str | None = None, scheme: str = "ha_entity",
                 finder: EntityFinder | None = None) -> None:
        if site and finder is None:
            raise ValueError(f"adapter {name!r} has a site, so it needs lattice in the config to find its entities")
        self.name = name
        self.url = url.rstrip("/")
        self.token = env(token) or ""
        self.entities = entities or {}
        self.site, self.scheme, self.finder = site, scheme, finder
        self.timeout = timeout
        self.transport = transport

    async def _entity(self, target: str) -> str:
        """The target's entity, read again each time: nothing is cached."""
        if target in self.entities:
            return self.entities[target]
        if not self.site or self.finder is None:
            raise AdapterError(f"{target} has no Home Assistant entity in adapter {self.name!r}")
        try:
            entity = await self.finder.name_of(target, self.scheme, self.site)
        except NotKnown as e:
            raise AdapterError(f"{target} has no one Home Assistant entity: {e}") from e
        except Exception as e:
            raise AdapterError(f"can't tell which Home Assistant entity {target} is: Lattice did not answer "
                               f"({type(e).__name__})") from e
        if not _ENTITY.fullmatch(entity):  # Home Assistant takes ``all`` and lists too, which are more than the target
            raise AdapterError(f"{target}'s Home Assistant entity in Lattice isn't one entity id: {entity!r}")
        if known := [t for t, e in self.entities.items() if e == entity]:  # a policy may name only that one
            raise AdapterError(f"{entity} is {known[0]} in adapter {self.name!r}, so ask for that")
        return entity

    async def offers(self, target: str) -> list[str | Offer]:
        """The services that switch or set this kind of entity. Only those Helm can see the effect of."""
        entity = await self._entity(target)
        domain = entity.partition(".")[0]
        if domain == "climate":
            return [await self._climate(entity, min(self.timeout, READ))]
        return [a for a in _AFTER if a.startswith(domain + ".")]

    def _http(self, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.url, timeout=timeout or self.timeout, transport=self.transport,
                                 headers={"Authorization": f"Bearer {self.token}"})

    async def _climate(self, entity: str, timeout: float | None = None) -> Offer:
        """Reads the thermostat, since what it takes depends on its mode, and the unit its house uses."""
        try:
            async with self._http(timeout) as http:
                state, house = await asyncio.gather(http.get(f"/api/states/{entity}"), http.get("/api/config"))
            state.raise_for_status()
            house.raise_for_status()
            return _thermostat(state.json(), house.json()["unit_system"]["temperature"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("can't read %s: %s", entity, type(e).__name__)
            return Offer(action=SET_TEMPERATURE, why_not="Home Assistant did not say what it is set to, so ask again later")

    async def _request(self, cmd: Command) -> tuple[str, dict[str, Any]]:
        domain, _, service = cmd.action.partition(".")
        if not _NAME.fullmatch(domain) or not _NAME.fullmatch(service):  # it goes into the URL: a ``/`` would lead elsewhere
            raise AdapterError(f"action {cmd.action!r} must be <domain>.<service>")
        if named := [k for k in _TARGETS if k in cmd.params]:
            raise AdapterError(f"a command acts on its target only, so its params can't have {', '.join(named)}")
        entity = await self._entity(cmd.target)
        if cmd.acts_on not in (None, entity):  # what was approved is not what it would act on
            raise AdapterError(f"{cmd.target} was {cmd.acts_on} when this was asked for and is {entity} now, so ask again")
        return f"/api/services/{domain}/{service}", {"entity_id": entity, **cmd.params}

    async def _fits(self, cmd: Command, entity: str) -> None:
        """Refuses a temperature the thermostat can't take as it is now. Its mode may have changed since it was asked for."""
        if why := _misfit(await self._climate(entity), cmd.params):
            raise AdapterError(why)

    async def dry_run(self, cmd: Command) -> dict[str, Any]:
        path, body = await self._request(cmd)
        out = {"would": f"POST {self.url}{path}", "body": body, "acts_on": body["entity_id"]}
        if cmd.action == SET_TEMPERATURE:
            await self._fits(cmd, body["entity_id"])
            return out | {"expected": {"ref": body["entity_id"],
                                       "attributes": {k: v for k, v in cmd.params.items() if k in _TARGET}}}
        after = _AFTER.get(cmd.action)
        if after == "on" and any(k.startswith("brightness") and v in (0, "0") for k, v in cmd.params.items()):
            after = "off"  # Home Assistant turns a light off when told to turn it on at no brightness
        return out | ({"expected": {"ref": body["entity_id"], "value": after}} if after else {})

    async def execute(self, cmd: Command) -> dict[str, Any]:
        if cmd.acts_on is None and cmd.target not in self.entities:  # asked for before this adapter looked entities up
            raise AdapterError(f"what {cmd.target} was when this was asked for isn't known, so ask again")
        path, body = await self._request(cmd)
        if cmd.action == SET_TEMPERATURE:
            await self._fits(cmd, body["entity_id"])
        async with self._http() as http:
            r = await http.post(path, json=body)
        if r.status_code >= 400:
            raise AdapterError(f"Home Assistant answered {r.status_code}: {r.text[:300]}")
        return {"status": r.status_code, "changed": r.json() if r.content else []} | _clock(r)


def build_adapter(name: str, raw: dict[str, Any], finder: EntityFinder | None = None) -> Adapter:
    opts = {k: v for k, v in raw.items() if k not in ("type", "exercise")}  # who may use it is for the setups to go by
    kind = raw.get("type", "log")
    if kind == "log":
        return LogAdapter(name)
    if kind == "homeassistant":
        return HomeAssistantAdapter(name, finder=finder, **opts)
    cls = load("helm.adapters", kind)
    adapter: Adapter = cls(name, **opts)
    return adapter
