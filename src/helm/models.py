"""Commands: a request to change something, and everything that happened to it."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, model_validator


class CommandState(StrEnum):
    PENDING = "pending"        # waiting for approvals
    BLOCKED = "blocked"        # refused by policy, a limit or an interlock; never ran
    REJECTED = "rejected"      # a person said no, and why
    CANCELLED = "cancelled"    # its owner withdrew it
    EXPIRED = "expired"        # nobody approved it in time
    RUNNING = "running"        # sent to its adapter
    SUCCEEDED = "succeeded"
    FAILED = "failed"

    @property
    def final(self) -> bool:
        return self not in (CommandState.PENDING, CommandState.RUNNING)


class ActorKind(StrEnum):
    """What an actor is. Only a person may decide a command."""

    PERSON = "person"
    AGENT = "agent"
    SERVICE = "service"

    @classmethod
    def of(cls, name: str) -> ActorKind:
        """The kind a name declares by its prefix, ``agent:seer`` or ``service:dispatch``; any other name is taken
        for a person's. A bare ``agent`` is what the MCP server's callers are called when they give no name."""
        prefix = name.strip().lower().partition(":")[0].strip()
        return cls(prefix) if prefix in (cls.AGENT, cls.SERVICE) else cls.PERSON


class Approval(BaseModel):
    by: str
    by_id: str | None = Field(None, description="The sign-in provider's id for them, when they signed in")
    at: datetime
    note: str = ""
    checked: list[str] = Field(default_factory=list, description="The checks of a restart that they say they made, by id")


class Check(BaseModel):
    id: str
    says: str = Field(description="What has to be so, in words")


class Restarting(BaseModel):
    """What makes a command a restart of equipment, and what it takes (areed145/relay#866)."""

    because: str = Field(description="Why this isn't an ordinary start")
    checks: list[Check] = Field(description="What whoever asks, if a person, and everyone who approves have to have checked")
    people: int = Field(description="How many people besides whoever asks have to approve")


class Owner(BaseModel):
    """Someone a waiting command was given to after it was asked for, such as the next shift."""

    name: str
    id: str | None = Field(None, description="The sign-in provider's id for them, when known")
    at: datetime


class Expected(BaseModel):
    """What the world shows once a command took effect: a last value on Relay of the command's target, or its attributes."""

    value: Any = Field(None, description="What it should be, such as 'on' or 'locked'; null when its attributes say it")
    attributes: dict[str, Any] | None = Field(None, description="What the value's attributes should be, such as a thermostat's "
                                                                "temperature: 72, which is no part of the value itself")
    ref: str | None = Field(None, description="The source's own name for the thing, such as light.porch")
    component: str | None = Field(None, description="Which of the target's components shows it")
    entity: str | None = Field(None, description="Which entity shows it, as the catalog says; null: the target")
    signal: str | None = Field(None, description="The interface signal it is, as the catalog says")
    tolerance: float | None = Field(None, description="How far from it a number may be and still count; null: not at all")


class Param(BaseModel):
    """A value someone has to give for an action."""

    name: str = Field(description="What the action calls it, such as temperature")
    min: float | None = Field(None, description="The lowest it may be, by the equipment and the policy both")
    max: float | None = None
    step: float | None = Field(None, description="What it goes up and down by")
    unit: str | None = None
    allowed: list[Any] | None = Field(None, description="The only values the policy allows, if it lists them")
    now: Any | None = Field(None, description="What it is set to now")


class Offer(BaseModel):
    """An action that makes sense for a target now, as its adapter says it."""

    action: str
    params: list[Param] = Field(default_factory=list, description="The values it needs; empty for one that needs none")
    why_not: str | None = Field(None, description="Why the equipment can't take it now, such as a thermostat that is off")


class ConfirmState(StrEnum):
    WAITING = "waiting"          # the adapter is done; watching for the world to show it
    CONFIRMED = "confirmed"      # the world shows it
    UNCONFIRMED = "unconfirmed"  # it didn't in time; someone has to look


class Confirmation(BaseModel):
    state: ConfirmState = ConfirmState.WAITING
    expected: Expected
    until: datetime
    since: datetime = Field(description="When its adapter was given the command")
    before: datetime | None = Field(None, description="The time of the last value there was then; null: none, or not known")
    was: Any | None = Field(None, description="What that value was, if Relay called it good")
    already: bool = Field(False, description="Whether that value was as expected already")
    clock_s: float = Field(0, description="How many seconds the equipment's clock is ahead of Helm's, if its adapter said so")
    ahead_s: int | None = Field(None, description="Set when a value came from the future: a clock is ahead by this or more")
    saw: Any | None = Field(None, description="The value last seen")
    at: datetime | None = Field(None, description="When it was confirmed, or given up on")
    why: str | None = None


class Asking(BaseModel):
    """The first of two people who want to lift somebody else's hold for work."""

    by: str
    by_id: str | None = None
    reason: str
    at: datetime


class Hold(BaseModel):
    """A person's stop on one waiting command, one entity or one site. It lasts until an approver lifts it, or, with
    ``for_work``, until the person who placed it does."""

    id: str
    command_id: str | None = Field(None, description="The one waiting command it is on")
    target: str | None = Field(None, description="The Lattice entity id it is on: no command to it runs")
    site: str | None = Field(None, description="The site it is on: no command to anything there runs")
    for_work: bool = Field(False, description="Someone is working on the target: "
                                              "what is part of it is held too, and it is theirs to lift")
    only_at: str | None = Field(None, description="The site of the exercise it is part of: it stops nothing anywhere else")
    by: str
    by_id: str | None = Field(None, description="The sign-in provider's id for them, when they signed in")
    reason: str = ""
    at: datetime
    override_asked: Asking | None = Field(None, description="Somebody else who wants to lift this hold for work, where that "
                                                            "takes two people")
    lifted_by: str | None = None
    lifted_by_id: str | None = None
    lifted_at: datetime | None = None
    lift_reason: str | None = None
    overridden: bool = Field(False, description="Whether someone else lifted a hold for work")


class Command(BaseModel):
    id: str
    target: str = Field(description="The Lattice entity id the command acts on")
    action: str = Field(description="What to do, such as 'light.turn_on' or 'valve.set_position'")
    call: str | None = Field(None, description="For an action from the catalog: the adapter's action that carries it out")
    params: dict[str, Any] = Field(default_factory=dict)
    requested_by: str
    requested_by_id: str | None = Field(None, description="The sign-in provider's id for a person who signed in")
    owner: str = Field("", description="Whose it is to follow and cancel: who asked, until it is reassigned")
    owner_id: str | None = None
    owners: list[Owner] = Field(default_factory=list, description="Everyone it was reassigned to, oldest first")
    reason: str = ""
    case_id: str | None = None
    correlation: str | None = None
    key: str | None = Field(None, description="What its requester asked for it with, to be able to ask again")
    site: str | None = Field(None, description="Where the target is; null when that isn't known, or no rule here is for one site")
    adapter: str | None = None
    # what the adapter found the target to be when this was asked for, such as a Home Assistant entity
    acts_on: str | None = None
    policy: str | None = None
    approvals_needed: int = 0
    approvers: list[str] = Field(default_factory=list, description="Roles that may approve; empty means anyone else")
    own_approval: bool = Field(False, description="Whether the requester's own approval counts, if they have the role")
    approvals: list[Approval] = Field(default_factory=list)
    restart: Restarting | None = Field(None, description="Set when this starts equipment again, which takes more than a start")
    checked: list[str] = Field(default_factory=list, description="The checks that whoever asked says they made, by id")
    state: CommandState = CommandState.PENDING
    reasons: list[str] = Field(default_factory=list, description="Why it was blocked, rejected or failed")
    result: dict[str, Any] | None = None
    expected: Expected | None = Field(None, description="What should be seen once it took effect; null: Helm can't tell")
    confirmation: Confirmation | None = Field(None, description="Whether it was, once the adapter succeeded")
    created: datetime
    updated: datetime
    expires: datetime | None = None

    @property
    def names(self) -> tuple[str, ...]:
        """What rules can know its action by. A rule for ``lock.*`` holds for ``lockable.lock`` too, when that is its call."""
        return (self.action, self.call) if self.call else (self.action,)

    def called(self) -> Command:
        """The command as its adapter gets it, in the adapter's own words."""
        return self.model_copy(update={"action": self.call}) if self.call else self

    @model_validator(mode="after")
    def _owned(self) -> Command:
        """Whoever asked for a command owns it until it is reassigned, also one stored before commands had owners."""
        if not self.owner:
            self.owner, self.owner_id = self.requested_by, self.requested_by_id
        return self
