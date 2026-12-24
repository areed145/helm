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
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .models import Confirmation, ConfirmState, Expected

EVERY = 1.0  # seconds between two looks
LOOK = 3.0  # seconds to wait for Relay to say a last value
SKEW = timedelta(seconds=5)  # how far the clock of a site may be from Helm's
PATIENCE = timedelta(minutes=5)  # past the deadline, while Relay doesn't answer


def same(a: Any, b: Any) -> bool:
    """Whether two values say the same. Home Assistant sends every state as text, so ``40`` is ``"40.0"``."""
    if a == b:
        return True
    if isinstance(a, bool) or isinstance(b, bool):
        return False
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return False


def seen(states: list[dict[str, Any]], want: Expected) -> dict[str, Any] | None:
    """The last value that shows whether ``want`` came true: by the source's own name for the thing, or by component.
    None when there is none, or more than one that could be meant and they differ."""
    found = [c for s in states for name, c in s["components"].items()
             if (want.ref is None or c.get("ref") == want.ref) and (want.component is None or name == want.component)]
    if not found or not all(same(c["value"], found[0]["value"]) for c in found):
        return None
    newest: dict[str, Any] = max(found, key=when)
    return newest


def when(value: dict[str, Any]) -> datetime:
    """When a last value was true, by the clock of whoever said it."""
    return datetime.fromisoformat(str(value["time"]))


def judge(c: Confirmation, value: dict[str, Any] | None, heard: bool, at: datetime) -> Confirmation:
    """The confirmation after one more look.

    Proof is a value from after the command, by its own time and not by when it got here: after a link drop, old ones arrive
    late. What was there before proves nothing while a newer one may still come, since it can be the state that the command
    before this one is about to change. At the deadline it counts if it was as asked all along and Relay calls it good:
    equipment that is already so has nothing to report. Without an answer from Relay Helm looks for a while longer."""
    out = c.model_copy()
    if heard:
        out.saw = value["value"] if value else None
    right = heard and value is not None and same(value["value"], c.expected.value)
    t = when(value) if value else None
    after = t is not None and t >= c.since - SKEW and (c.before is None or t > c.before)
    missed = after and t is not None and t > c.until + SKEW  # it changed since; what it was in time isn't known
    if right and value and after and not missed and value["quality"] != "bad":
        out.state, out.at = ConfirmState.CONFIRMED, at
        return out
    if at < c.until or (not heard and at < c.until + PATIENCE):
        return out
    if right and value and not after and c.already and value["quality"] == "good":
        out.state, out.at, out.why = ConfirmState.CONFIRMED, at, "it was already so"
        return out
    name = c.expected.ref or c.expected.component
    out.state, out.at = ConfirmState.UNCONFIRMED, at
    if not heard:
        out.why = "Relay did not answer"
    elif value is None:
        out.why = f"Relay has no one last value of {name}"
    elif missed:
        out.why = f"Helm couldn't look in time, and {name} has changed since"
    elif not right:
        out.why = f"{name} is {value['value']}, not {c.expected.value}"
    elif after or c.already:
        out.why = f"{name} was last {value['value']}, and that value is {value['quality']}"
    else:
        out.why = f"{name} was last {value['value']} before the command, and nothing newer came"
    return out
