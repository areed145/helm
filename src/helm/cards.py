"""What Helm says about one thing, as the cards that every piece offers in one shape (Relay's docs/reference/cards.md): the
commands that wait for a person, what holds its commands, and the commands before. Whoever shows them, such as Conn, needs to know
nothing about Helm. Asking for a command isn't a card: the screen does that itself."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .holds import EVERYWHERE
from .models import Command, CommandState, ConfirmState, Hold
from .sight import Sight

MOST = 50  # rows in one card
OPEN = 1000  # commands that wait or run, looked at for those about what is in the thing
Row = dict[str, Any]

STANDS = {
    CommandState.PENDING: "waiting for approval",
    CommandState.RUNNING: "running",
    CommandState.SUCCEEDED: "done",
    CommandState.FAILED: "failed",
    CommandState.BLOCKED: "not allowed",
    CommandState.REJECTED: "rejected",
    CommandState.CANCELLED: "withdrawn",
    CommandState.EXPIRED: "nobody approved it in time",
}


def _card(card: str, title: str, rank: str, rows: list[Row]) -> list[Row]:
    """The card, or none when it has nothing to say."""
    full = [{k: v for k, v in r.items() if v} for r in rows]
    return [{"id": card, "title": title, "rank": rank, "rows": full[:MOST], "total": len(full)}] if full else []


def called(cmd: Command) -> str:
    """``valve.set_position`` with its values, as a person says it: *Set position: position 40*."""
    does = cmd.action.rpartition(".")[2].replace("_", " ").strip() or cmd.action
    with_ = ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in cmd.params.items())
    return does[:1].upper() + does[1:] + (f": {with_}" if with_ else "")


def _row(cmd: Command, unreal: set[str]) -> Row:
    """One command and how it stands. One that failed or was never seen to work stands out."""
    stands, tone = STANDS[cmd.state], "warning" if cmd.state is CommandState.PENDING else None
    if cmd.state in (CommandState.FAILED, CommandState.BLOCKED):
        tone = "warning"
    if cmd.state is CommandState.SUCCEEDED and cmd.confirmation:
        if cmd.confirmation.state is ConfirmState.CONFIRMED:
            stands = "done, and seen to work"
        elif cmd.confirmation.state is not ConfirmState.WAITING:
            stands, tone = "sent, and not seen to work", "warning"
    why = "; ".join(cmd.reasons) if cmd.state is not CommandState.SUCCEEDED else ""
    notes = [stands + (f": {why}" if why else ""), f"asked by {cmd.requested_by}" + (f", {cmd.reason}" if cmd.reason else "")]
    return {
        "text": called(cmd),
        "label": "Exercise" if cmd.site in unreal else None,
        "note": ", ".join(notes),
        "at": cmd.created.isoformat(),
        "tone": tone,
        "to": {"kind": "command", "id": cmd.id},
    }


def _hold(h: Hold, unreal: set[str]) -> Row:
    place = "Everything" if h.site == EVERYWHERE else f"Everything at {h.site}"
    on = place if h.site else "This command" if h.command_id else None
    text = f"{h.by} is working on it" if h.for_work else f"On hold by {h.by}"
    to = {"kind": "command", "id": h.command_id} if h.command_id else {"kind": "entity", "id": h.target} if h.target else None
    label = on or ("Exercise" if (h.only_at or h.site) in unreal else None)
    return {"text": text, "label": label, "note": h.reason, "at": h.at.isoformat(), "tone": "warning", "to": to}


def about(sight: Sight, entity: str, inside: Iterable[str] = ()) -> list[Row]:
    """The cards about a thing, of what the caller may see. ``inside`` has the things in it, for what waits or is on hold."""
    svc, within = sight.svc, {entity, *inside}
    unreal = svc.exercises()
    own = sight.commands(MOST * 4, target=entity)
    waits = [c for c in sight.commands(OPEN, state=CommandState.PENDING) if c.target in within]
    runs = [c for c in sight.commands(OPEN, state=CommandState.RUNNING) if c.target in within]
    now = {c.id for c in (*waits, *runs)}
    sites = {EVERYWHERE, *(c.site for c in (*own, *waits) if c.site)}  # where the thing is, as far as its commands say
    holds = [h for h in sight.holds(svc.holds.active()) if h.target in within or h.command_id in now or h.site in sites]
    return [
        *_card("waiting", "Commands waiting for approval", "act", [_row(c, unreal) for c in waits]),
        *_card("holds", "On hold", "act", [_hold(h, unreal) for h in holds]),
        *_card("running", "Commands running now", "know", [_row(c, unreal) for c in runs]),
        *_card("past", "Past commands", "reference", [_row(c, unreal) for c in own if c.state.final]),
    ]
