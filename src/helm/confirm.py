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

from datetime import datetime
from typing import Any

from .models import Confirmation, ConfirmState, Expected

EVERY = 1.0  # seconds between two looks
LOOK = 3.0  # seconds to wait for Relay to say a last value


def seen(states: list[dict[str, Any]], want: Expected) -> dict[str, Any] | None:
    """The last value that shows whether ``want`` came true: by the source's own name for the thing, or by component.
    None when there is none, or more than one that could be meant and they differ."""
    found = [c for s in states for name, c in s["components"].items()
             if (want.ref is None or c.get("ref") == want.ref) and (want.component is None or name == want.component)]
    return found[0] if found and all(c["value"] == found[0]["value"] for c in found) else None


def mark(value: dict[str, Any] | None) -> str:
    """Which message a last value is from, to tell a new one from the one that was there before."""
    return "" if value is None else str(value.get("message") or value["time"])


def judge(c: Confirmation, value: dict[str, Any] | None, heard: bool, at: datetime) -> Confirmation:
    """The confirmation after one more look. A value that was there before the command proves nothing while a newer one may
    still come, since it can be the state the command before this one is about to change. At the deadline it does count,
    when Relay calls it good: the thing was already so."""
    out = c.model_copy()
    if heard:
        out.saw = value["value"] if value else None
    late = at >= c.until
    if heard and value and value["value"] == c.expected.value:
        new = c.before is not None and mark(value) != c.before
        if (new and value["quality"] != "bad") or (late and value["quality"] == "good"):
            out.state, out.at, out.why = ConfirmState.CONFIRMED, at, None if new else "it was already so"
            return out
    if late:
        name = c.expected.ref or c.expected.component
        out.state, out.at = ConfirmState.UNCONFIRMED, at
        if not heard:
            out.why = "Relay did not answer"
        elif value is None:
            out.why = f"Relay has no last value of {name}"
        elif value["value"] == c.expected.value:
            out.why = f"{name} was {value['value']} before, and its last value is {value['quality']}"
        else:
            out.why = f"{name} is {value['value']}, not {c.expected.value}"
    return out
