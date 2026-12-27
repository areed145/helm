"""Whether a command took effect. An adapter's success says the equipment took the order, not that it did it, so Helm
watches the target's last value on Relay for what the command should have caused, and says ``confirmed`` or
``unconfirmed``. It never sends the command again.

What to look for comes from the adapter, which knows that ``light.turn_on`` leaves ``light.porch`` at ``on``, or from the
policy, which can name a better witness: the door's own sensor instead of the lock.

    policies:
      - name: locks
        match: {action: "lock.lock"}
        confirm: {within: 1m}                                  # the adapter's own expectation, given longer
      - name: pump
        match: {action: "switch.turn_on", target: "lt-01jpump"}
        confirm: {component: power, value: "on", within: 2m}   # another component of the same entity
      - name: scenes
        match: {action: "scene.*"}
        confirm: false                                         # nothing to look for
      - name: chokes
        match: {action: "choke.set"}
        limits: {percent: {min: 0, max: 100, required: true}}
        confirm: {component: position, param: percent, tolerance: 1}   # what was asked for, give or take 1

A thermostat's state is its mode, and its temperature is one of the attributes that came with it. An adapter can expect those too.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from math import isclose, isfinite
from typing import Any

from .models import Confirmation, ConfirmState, Expected

EVERY = 1.0  # seconds between two looks
LOOK = 3.0  # seconds to wait for Relay to say a last value
SKEW = timedelta(seconds=5)  # how far the clock of a site may be from Helm's before it counts
PATIENCE = timedelta(minutes=5)  # past the deadline, or the first look without an answer, while Relay doesn't answer


def same(a: Any, b: Any, tolerance: float | None = None) -> bool:
    """Whether two values say the same. Home Assistant sends every state as text, so ``40`` is ``"40.0"``. With a
    ``tolerance``, numbers that far apart do too."""
    if a == b:
        return True
    if isinstance(a, bool) or isinstance(b, bool):
        return False
    try:
        apart = abs(float(a) - float(b))
        return apart == 0 or (tolerance is not None and (apart <= tolerance or isclose(apart, tolerance)))
    except (TypeError, ValueError):
        return False


def agree(a: Any, b: Any) -> bool:
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(v, b[k]) for k, v in a.items())
    return same(a, b)


def shown(value: dict[str, Any], want: Expected) -> Any:
    """What a last value says about what is looked for: the value, or those of its attributes that ``want`` names."""
    if want.attributes is None:
        return value["value"]
    has = value.get("attributes") or {}
    return {name: has.get(name) for name in want.attributes}


def right(value: dict[str, Any], want: Expected) -> bool:
    if want.attributes is None:
        return same(value["value"], want.value, want.tolerance)
    has = shown(value, want)
    return all(has[name] is not None and same(has[name], v, want.tolerance) for name, v in want.attributes.items())


def words(says: Any) -> str:
    """``cool``, or ``at temperature 72`` for attributes."""
    if not isinstance(says, dict):
        return str(says)
    return "at " + ", ".join(f"no {k}" if v is None else f"{k} {v}" for k, v in says.items())


def seen(states: list[dict[str, Any]], want: Expected) -> dict[str, Any] | None:
    """The last value that shows whether ``want`` came true: by the source's own name for the thing, or by component.
    None when there is none, or more than one that could be meant and they differ."""
    found = [c for s in states for name, c in s["components"].items()
             if (want.ref is None or c.get("ref") == want.ref) and (want.component is None or name == want.component)]
    if not found or not all(agree(shown(c, want), shown(found[0], want)) for c in found):
        return None
    never = datetime.min.replace(tzinfo=UTC)
    newest: dict[str, Any] = max(found, key=lambda c: when(c, want) or never)
    return newest


def _time(t: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(t)
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def when(value: dict[str, Any], want: Expected) -> datetime | None:
    """When a last value came to be so, by the clock of whoever said it, or None if that can't be read. An old value that is
    said again has a new ``time``, so what the source says about when it ``changed`` goes first. For an attribute that is no
    use: a thermostat's state stays ``cool`` when its temperature is set. So it is when they were said."""
    said = _time(value.get("time"))
    return said if want.attributes is not None else _time(value.get("changed")) or said


def clock_s(result: Any) -> float:
    """How far ahead of Helm's the equipment's clock is, as an adapter may say in its result. 0 when it doesn't."""
    s = result.get("clock_s") if isinstance(result, dict) else None
    return float(s) if isinstance(s, int | float) and not isinstance(s, bool) and isfinite(s) else 0.0


def same_clock(states: list[dict[str, Any]], value: dict[str, Any] | None, acts_on: str | None) -> bool:
    """Whether a value has its time from what the command acts on. A policy can name a witness that another system watches, by
    another clock."""
    if value is None or acts_on is None:
        return False
    for s in states:
        here = list(s["components"].values()) + list(s.get("stale", {}).values())
        if any(v is value for v in here):
            return any(v.get("ref") == acts_on and v.get("source") == value.get("source") for v in here)
    return False


def judge(c: Confirmation, value: dict[str, Any] | None, heard: bool, at: datetime,
          unheard: datetime | None = None, their_clock: bool = True) -> Confirmation:
    """The confirmation after one more look.

    Proof is a value that came to be so after the command, by its own time and not by when it got here: after a link drop, old
    ones arrive late. What was there before proves nothing while a newer one may still come, since it can be the state that the
    command before this one is about to change. At the deadline it counts if it was as asked all along and Relay calls it good:
    equipment that is already so has nothing to report. Without an answer from Relay Helm looks for a while longer, counted
    from ``unheard``, its first look that got none.

    Times are compared by the site's clock, as far as the adapter said how that differs and ``their_clock`` gave the value its
    time. A value from the future shows that a clock is ahead by more than Helm knows, and then its times prove nothing."""
    out, want = c.model_copy(), c.expected
    if heard:
        out.saw = shown(value, want) if value else None
    good = heard and value is not None and right(value, want)
    quality = value.get("quality") if value else None
    clock = timedelta(seconds=c.clock_s if their_clock else 0)
    since, until = c.since + clock, c.until + clock
    t = when(value, want) if value else None
    if t and t > at + clock + SKEW and out.ahead_s is None:
        out.ahead_s = round((t - at - clock).total_seconds())
    newer = t is not None and (c.before is None or t > c.before)
    after = newer and t is not None and t >= since - SKEW
    missed = after and t is not None and t > until + SKEW  # it changed since; what it was in time isn't known
    # attributes that were already as asked may only have been said again, and a number that was near enough already may only
    # waver, so they wait for the deadline as well
    again = (want.attributes is not None or want.tolerance is not None) and c.already
    if good and after and not again and not missed and out.ahead_s is None and quality != "bad":
        out.state, out.at = ConfirmState.CONFIRMED, at
        return out
    if at < c.until or (not heard and at < max(c.until, unheard or at) + PATIENCE):
        return out
    if good and c.already and quality == "good" and (not newer or (again and out.ahead_s is None)):
        out.state, out.at, out.why = ConfirmState.CONFIRMED, at, "it was already so"
        return out
    name, says = want.ref or want.component or want.signal, words(shown(value, want)) if value else ""
    out.state, out.at = ConfirmState.UNCONFIRMED, at
    if not heard:
        out.why = "Relay did not answer"
    elif value is None:
        out.why = f"Relay has no one last value of {name}"
    elif t is None:
        out.why = f"{name} is {says}, and since when can't be read"
    elif missed and out.ahead_s is None:
        out.why = f"Helm couldn't look in time, and {name} has changed since"
    elif not good:
        out.why = f"{name} is {says}, not {words(want.value if want.attributes is None else want.attributes)}" + (
            f", give or take {want.tolerance:g}" if want.tolerance is not None else "")
    elif newer and out.ahead_s is not None:
        out.why = f"{name} is {says}, but its clock is ahead of Helm's by {out.ahead_s} s or more"
    elif newer and not after:
        out.why = (f"{name} became {says} {(since - t).total_seconds():.0f} s before the command by its own clock: "
                   "an old report that came late, or a clock that is behind")
    elif after or c.already:
        out.why = f"{name} was last {says}, and that value is {quality}"
    else:
        out.why = f"{name} was last {says} before the command, and nothing newer came"
    return out
