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


class Owner(BaseModel):
    """Someone a waiting command was given to after it was asked for, such as the next shift."""

    name: str
    id: str | None = Field(None, description="The sign-in provider's id for them, when known")
    at: datetime


class Hold(BaseModel):
    """A person's stop on one waiting command, one entity or one site. It lasts until an approver lifts it."""

    id: str
    command_id: str | None = Field(None, description="The one waiting command it is on")
    target: str | None = Field(None, description="The Lattice entity id it is on: no command to it runs")
    site: str | None = Field(None, description="The site it is on: no command to anything there runs")
    by: str
    by_id: str | None = Field(None, description="The sign-in provider's id for them, when they signed in")
    reason: str = ""
    at: datetime
    lifted_by: str | None = None
    lifted_by_id: str | None = None
    lifted_at: datetime | None = None
    lift_reason: str | None = None


class Command(BaseModel):
    id: str
    target: str = Field(description="The Lattice entity id the command acts on")
    action: str = Field(description="What to do, such as 'light.turn_on' or 'valve.set_position'")
    params: dict[str, Any] = Field(default_factory=dict)
    requested_by: str
    requested_by_id: str | None = Field(None, description="The sign-in provider's id for a person who signed in")
    owner: str = Field("", description="Whose it is to follow and cancel: who asked, until it is reassigned")
    owner_id: str | None = None
    owners: list[Owner] = Field(default_factory=list, description="Everyone it was reassigned to, oldest first")
    reason: str = ""
    case_id: str | None = None
    correlation: str | None = None
    adapter: str | None = None
    # what the adapter found the target to be when this was asked for, such as a Home Assistant entity
    acts_on: str | None = None
    policy: str | None = None
    approvals_needed: int = 0
    approvers: list[str] = Field(default_factory=list, description="Roles that may approve; empty means anyone else")
    approvals: list[Approval] = Field(default_factory=list)
    state: CommandState = CommandState.PENDING
    reasons: list[str] = Field(default_factory=list, description="Why it was blocked, rejected or failed")
    result: dict[str, Any] | None = None
    created: datetime
    updated: datetime
    expires: datetime | None = None

    @model_validator(mode="after")
    def _owned(self) -> Command:
        """Whoever asked for a command owns it until it is reassigned, also one stored before commands had owners."""
        if not self.owner:
            self.owner, self.owner_id = self.requested_by, self.requested_by_id
        return self
