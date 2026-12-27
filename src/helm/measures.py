"""How commands went over the last days, counted from the commands themselves (areed145/relay#64)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from statistics import median

from pydantic import BaseModel, Field

from .models import Command, CommandState, ConfirmState

MOST_DAYS = 90


class Took(BaseModel):
    """How long something took, of the ones it has happened to."""

    count: int = 0
    median_s: float | None = None
    longest_s: float | None = None


class Seen(BaseModel):
    """Whether the commands that ran were seen to take effect. The four add up to those that succeeded."""

    confirmed: int = 0
    unconfirmed: int = Field(0, description="Not seen to work in time: someone has to look")
    waiting: int = Field(0, description="Still being looked for")
    unknown: int = Field(0, description="Nothing says what to look for, so Helm can't tell")


class Measures(BaseModel):
    site: str
    days: int
    since: datetime
    until: datetime
    commands: int = Field(description="Commands asked for")
    states: dict[CommandState, int] = Field(description="How many are in each state now; every state is there")
    seen: Seen
    approved: Took = Field(description="From asking to the last approval it needed, of the ones that a person had to approve")


def measure(commands: Iterable[Command], site: str, days: int, until: datetime) -> Measures:
    states = dict.fromkeys(CommandState, 0)
    seen, waits = Seen(), list[float]()
    for c in commands:
        states[c.state] += 1
        if c.state is CommandState.SUCCEEDED:
            match c.confirmation and c.confirmation.state:
                case ConfirmState.CONFIRMED:
                    seen.confirmed += 1
                case ConfirmState.UNCONFIRMED:
                    seen.unconfirmed += 1
                case ConfirmState.WAITING:
                    seen.waiting += 1
                case _:
                    seen.unknown += 1
        if c.approvals_needed and len(c.approvals) >= c.approvals_needed:
            waits.append(max(0.0, (max(a.at for a in c.approvals) - c.created).total_seconds()))
    approved = Took(count=len(waits), median_s=median(waits), longest_s=max(waits)) if waits else Took()
    return Measures(site=site, days=days, since=until - timedelta(days=days), until=until, commands=sum(states.values()),
                    states=states, seen=seen, approved=approved)
