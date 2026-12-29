"""Who is calling: every request to the HTTP API becomes an :class:`Actor`, a person, an agent or a service.

Three ways to say so, all as ``Authorization: Bearer ...``:

- **A caller's own token** (``http.callers``): a service or an agent, known by the token it was given.
- **A signed-in person's token** (``sign_in``): issued by an OpenID Connect provider, such as Pocket ID at home or
  Microsoft at work, and checked here against the provider's published keys. Conn passes it on with each action.
- **The shared token** (``http.token``), which says nothing about who is calling. The request then names its actor in
  its body and Helm takes its word for it. Once ``sign_in`` is on, a shared token may only read.

With none of the three configured, everything but a site's setup is open and names are taken as given.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Any

import httpx
from fastapi import Depends, HTTPException, Request
from pydantic import Field, field_validator, model_validator

from .id_token import Provider, ProviderDown, SignInError, roles_in, same
from .models import ActorKind
from .settings import Model, env
from .sight import Sight, fence

log = logging.getLogger("helm.signin")


class May(StrEnum):
    """What a caller may do. Anyone who gets in may read."""

    REQUEST = "request"  # preview, request, and cancel its own
    DECIDE = "decide"  # approve and reject; the policy's approver roles still apply
    SETUP = "setup"  # change what a site adds: its policies, routes and roles


class Caller(Model):
    """One caller with its own token. The name's prefix says what it is: ``agent:seer``, ``service:conn``, or a
    person's plain name."""

    name: str
    token: str | None = Field(None, description="Its token, normally ${ENV_VAR}; a caller without one can't get in")
    may: list[May] | None = Field(None, description="Default: a person may request and decide, any other only request. "
                                                    "Setup is only ever given by name")
    exercises: list[str] | None = Field(None, min_length=1, description="The sites of exercises it is for, and the only ones it "
                                                                        "may do anything at. Default: any site, real ones too")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("a caller needs a name")
        return v.strip()

    @field_validator("token")
    @classmethod
    def _token(cls, v: str | None) -> str | None:
        return env(v) or None

    @property
    def kind(self) -> ActorKind:
        return ActorKind.of(self.name)

    @model_validator(mode="after")
    def _only_people_decide(self) -> Caller:
        if self.may and May.DECIDE in self.may and self.kind is not ActorKind.PERSON:
            raise ValueError(f"{self.name} is not a person, and only a person may decide a command")
        if self.may and May.SETUP in self.may and self.kind is ActorKind.AGENT:
            raise ValueError(f"{self.name} is an agent, and an agent may not change the policies it is held to")
        return self

    def actor(self, roles: list[str]) -> Actor:
        default = [May.REQUEST, May.DECIDE] if self.kind is ActorKind.PERSON else [May.REQUEST]
        return Actor(self.name, self.kind, roles, frozenset(default if self.may is None else self.may), exercises=self.exercises)


class SignInConfig(Model):
    """The OpenID Connect provider people sign in with, and how its tokens name them."""

    issuer: str = Field(examples=["https://id.example.net"])
    audience: list[str] = Field(min_length=1, description="Whose tokens to accept: the client id of Conn, and of any console")
    name_claim: str = "preferred_username"
    roles_claim: str = "groups"
    roles: dict[str, list[str]] = Field(
        default_factory=dict, description="Group -> the roles it gives; a group not listed is a role of the same name"
    )
    timeout: float = 5.0


@dataclass(frozen=True)
class Actor:
    """Who a request is from. ``name`` is None when only the shared token (or nothing) vouches for it."""

    name: str | None
    kind: ActorKind | None
    roles: list[str] | None
    may: frozenset[May]
    id: str | None = None  # the provider's own id for a person, which stays the same when their name changes
    exercises: list[str] | None = None  # the only sites it may do anything at

    def named(self, given: str | None, field: str) -> str:
        """The name to record. A verified caller is itself and can't act as anyone else."""
        given = (given or "").strip()
        if self.name is None:
            if not given:
                raise HTTPException(422, f"{field} is needed: the request doesn't say who it is from")
            return given
        if given and given != self.name:
            raise HTTPException(403, f"this token is {self.name}'s, so it can't act as {given}")
        return self.name


# Who may approve what is decided by policies, so changing them always takes a caller's own token, on an open node too.
ANYONE = Actor(None, None, None, frozenset([May.REQUEST, May.DECIDE]))
READER = Actor(None, None, None, frozenset())


class SignIn:
    """Who a person's token says they are, and what that lets them do here."""

    def __init__(self, cfg: SignInConfig, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.cfg = cfg
        self._transport = transport
        self.provider = Provider(cfg.issuer, cfg.audience, cfg.name_claim, self._get)

    async def _get(self, url: str) -> Any:
        async with httpx.AsyncClient(timeout=self.cfg.timeout, transport=self._transport) as http:
            try:
                return (await http.get(url)).raise_for_status().json()
            except (httpx.HTTPError, httpx.InvalidURL) as e:
                raise ConnectionError(str(e)) from e

    async def person(self, token: str) -> Actor:
        try:
            name, claims = await self.provider.person(token)
        except ProviderDown as e:
            raise HTTPException(503, f"can't check a sign-in: {e}") from e
        roles = roles_in(claims, self.cfg.roles_claim, self.cfg.roles)
        return Actor(name, ActorKind.PERSON, roles, frozenset([May.REQUEST, May.DECIDE]), id=str(claims["sub"]))


class Door:
    """Lets a request in and says who it is from."""

    def __init__(
        self,
        token: str | None,
        callers: list[Caller],
        sign_in: SignInConfig | None,
        roles: Callable[[str], list[str]],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.token = token
        self.callers = callers
        self.sign_in = SignIn(sign_in, transport) if sign_in else None
        self.roles = roles
        for c in callers:
            if not c.token:
                log.warning("%s has no token set, so it can't get in", c.name)

    def caller(self, got: str) -> Actor | None:
        """The caller whose own token this is."""
        for c in self.callers:
            if c.token and same(got, c.token):
                return c.actor(self.roles(c.name))
        return None

    async def who(self, authorization: str) -> Actor:
        if not (self.token or self.callers or self.sign_in):
            return ANYONE
        got = authorization.removeprefix("Bearer ").strip()
        if got and (known := self.caller(got)):
            return known
        if got and self.token and same(got, self.token):
            return READER if self.sign_in else ANYONE
        if got and self.sign_in:
            try:
                return await self.sign_in.person(got)
            except SignInError as e:
                raise HTTPException(401, f"this sign-in was not accepted: {e}") from e
        raise HTTPException(401, "a valid bearer token is required")


def _needs(may: May | None = None) -> Callable[[Request], Awaitable[Actor]]:
    async def actor(request: Request) -> Actor:
        door: Door = request.app.state.door
        who = await door.who(request.headers.get("authorization", ""))
        if who.exercises is not None:
            fence(request, who.name, Sight(request.app.state.service, who.exercises))
        if may is not None and may not in who.may:
            if may is May.SETUP:
                raise HTTPException(403, f"{who.name or 'this request'} may not change a site's setup: "
                                         "that takes a caller with its own token and may: [setup]")
            if who.name is None:
                raise HTTPException(403, "the shared token may only read once sign-in is on: sign in, or use your own token")
            raise HTTPException(403, f"{who.name} may not {may.value} commands")
        return who

    return actor


# What a route asks for: anyone let in, someone who may request, who may decide, or who may change a site's setup.
Reader = Annotated[Actor, Depends(_needs())]
Requester = Annotated[Actor, Depends(_needs(May.REQUEST))]
Decider = Annotated[Actor, Depends(_needs(May.DECIDE))]
Installer = Annotated[Actor, Depends(_needs(May.SETUP))]
