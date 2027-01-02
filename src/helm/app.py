"""The HTTP API and the consoles, served by ``helm serve`` (default port 8102): the terminal console at ``/``
(:mod:`helm.terminal`) and the web page at ``/web``.

Every route except those and ``/healthz`` needs ``Authorization: Bearer ...`` once a token, a caller or sign-in is
configured. :mod:`helm.signin` turns it into who is asking.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, model_validator

from . import __version__, cards
from .by_project import MOST, ByProject
from .catalog import CatalogError
from .config import Config
from .db import Database
from .measures import MOST_DAYS
from .models import Command, CommandState, Hold
from .node import make_bus, mount_basics
from .second_person import LONG, Asked, WaitingChange
from .service import CommandError, HelmService
from .setups import NotTheirs, Setup, SetupError, Stored
from .sight import Sight
from .signin import Decider, Door, Installer, May, Reader, Requester

log = logging.getLogger("helm")


class CommandIn(BaseModel):
    target: str = Field(examples=["ent_01JPORCH"])
    action: str = Field(examples=["light.turn_on"])
    params: dict[str, Any] = Field(default_factory=dict, examples=[{"brightness_pct": 40}])
    requested_by: str | None = Field(None, description="Needed unless the token says who is asking")
    reason: str = ""
    case_id: str | None = None
    correlation: str | None = None
    causation: str | None = None
    key: str | None = Field(None, min_length=1, max_length=200, description="Asking again with the same key gives the command "
                                                                            "already asked for with it, and makes no other")
    checked: list[str] = Field(default_factory=list, max_length=50, description="For a restart: the checks you made, by id")
    exercise: bool = Field(False, description="Asked for in an exercise, so refused unless the target is part of one")


class PreviewIn(BaseModel):
    target: str
    action: str
    params: dict[str, Any] = Field(default_factory=dict)
    requested_by: str | None = None
    case_id: str | None = None


class DecisionIn(BaseModel):
    by: str | None = Field(None, description="Needed unless the token says who is asking")
    note: str = ""


class ApproveIn(DecisionIn):
    checked: list[str] = Field(default_factory=list, max_length=50, description="For a restart: the checks you made, by id")


class ReassignIn(BaseModel):
    to: str = Field(description="The person whose it is from now")
    by: str | None = Field(None, description="Needed unless the token says who is asking")
    owner: str | None = Field(None, alias="from", description="Whose it should be now; 409 if it isn't")
    handover_id: str | None = Field(None, description="The Dispatch handover this carries out")


class HoldIn(BaseModel):
    command_id: str | None = Field(None, description="One waiting command")
    target: str | None = Field(None, description="Every command to one Lattice entity")
    site: str | None = Field(None, description="Every command at one site")
    for_work: bool = Field(False, description="With a target: someone is working on it, so what is part of it is held too, and "
                                              "it is theirs to lift")
    by: str | None = Field(None, description="Needed unless the token says who is asking")
    reason: str = ""

    @model_validator(mode="after")
    def _one_thing(self) -> HoldIn:
        if sum(bool(v and v.strip()) for v in (self.command_id, self.target, self.site)) != 1:
            raise ValueError("a hold is on one thing: give a command_id, a target or a site")
        if self.for_work and not self.target:
            raise ValueError("a hold for work is on the equipment worked on: give a target")
        return self


class LiftIn(BaseModel):
    reason: str = Field(description="Why it is safe to go on")
    override: bool = Field(False, description="Lift someone else's hold for work. It is told apart on Relay and in the audit log")
    by: str | None = Field(None, description="Needed unless the token says who is asking")


class AnswerIn(BaseModel):
    by: str | None = Field(None, description="Needed unless the token says who is asking")
    why: str = Field("", max_length=LONG, description="Needed to turn down what somebody else asked for")


Why = Annotated[str, Query(max_length=LONG, description="For what takes two people: why, for whoever agrees")]


def build_service(cfg: Config) -> HelmService:
    return HelmService(cfg, Database(cfg.store), make_bus(cfg))


async def call(fn: Callable[[], Awaitable[Command | Hold]]) -> dict[str, Any]:
    try:
        return (await fn()).model_dump(mode="json")
    except LookupError as e:
        raise HTTPException(404, str(e)) from e
    except CommandError as e:
        raise HTTPException(409, str(e)) from e


Project = Annotated[str | None, Query(min_length=1, description="Only of this project, as GET /api/projects names it")]


def found(fn: Callable[[], Stored]) -> Stored:
    try:
        return fn()
    except LookupError as e:
        raise HTTPException(404, str(e)) from e


def _serve_terminal(app: FastAPI, cfg: Config) -> bool:
    """Serve the terminal console at ``/``, reading this Helm over its own API. False when it can't be."""
    http = cfg.http
    if not http.console:
        return False
    if (cfg.sign_in or http.callers) and not http.token:
        log.info("no terminal console at /: it uses http.token, and there is none")
        return False
    try:
        from .terminal import mount
        from .tui import MOVED, TABS
    except ImportError as e:
        log.warning("the terminal console needs the tui extra (%s); serving the web page only", e)
        return False
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(http.host, http.host)
    command = [sys.executable, "-m", "helm", "--url", f"http://{f'[{host}]' if ':' in host else host}:{http.port}"]
    mount(app, piece="helm", command=command, env={"HELM_TOKEN": http.token} if http.token else {}, token=http.token,
          sign_in=http.console_sign_in, tabs=[*TABS, *MOVED], limit=http.consoles)  # fmt: skip
    return True


def create_app(cfg: Config, service: HelmService | None = None, *, start: bool = True,
               transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    svc = service or build_service(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if start:
            await svc.start()
        try:
            yield
        finally:
            if start:
                await svc.stop()

    app = FastAPI(title="Helm", version=__version__, lifespan=lifespan,
                  description="Control: approval-gated commands to equipment, with interlocks, limits and an audit log.")
    app.state.service = svc

    @app.exception_handler(Asked)
    async def asked(_: Request, e: Asked) -> JSONResponse:
        """It takes two people, so nothing was changed yet: 202, with what waits."""
        return JSONResponse({"asked": True, "waiting": e.waiting.model_dump(mode="json"), "says": str(e)}, 202)

    app.state.door = Door(cfg.http.token, cfg.http.callers, cfg.sign_in, svc.roles_of, transport)
    mount_basics(app, svc.health)
    if not _serve_terminal(app, cfg):

        @app.get("/", include_in_schema=False)
        async def console() -> RedirectResponse:
            return RedirectResponse("web")

    @app.get("/api/info")
    async def info(who: Reader) -> dict[str, Any]:
        return svc.info() | {"version": __version__}

    @app.get("/api/me")
    async def me(who: Reader) -> dict[str, Any]:
        """Who this request is from, as Helm sees it. ``name`` is null when the token doesn't say."""
        return {"name": who.name, "kind": who.kind, "roles": who.roles or [], "may": sorted(who.may)}

    @app.get("/api/measures", summary="How commands went")
    async def measures(who: Reader, days: int = Query(7, ge=1, le=MOST_DAYS)) -> dict[str, Any]:
        """The commands asked for in the last ``days``: what became of them, whether they were seen to work, and how long
        approval took."""
        return svc.measures(days).model_dump(mode="json")

    @app.get("/api/projects", summary="The projects this Helm acts in")
    async def projects(who: Reader) -> list[dict[str, Any]]:
        """Each is a namespace in Lattice (``name``) and its ``sites``; ``own`` is this node's. ``open`` counts the commands that
        wait for approval there."""
        return ByProject(svc).listed()

    @app.get("/api/policies")
    async def policies(who: Reader, project: Project = None) -> list[dict[str, Any]]:
        return [p.model_dump(mode="json") for p in (ByProject(svc).policies(project) if project else svc.in_force())]

    @app.get("/api/setups", summary="What each site adds to this node")
    async def setups(who: Reader, project: Project = None) -> list[dict[str, Any]]:
        rows = ByProject(svc).setups(project) if project else svc.setups.all()
        return [s.model_dump(mode="json", exclude_unset=True) for s in rows]

    @app.get("/api/setups/{site}", summary="What one site adds")
    async def setup(who: Reader, site: str) -> dict[str, Any]:
        return found(lambda: svc.setup(site)).model_dump(mode="json", exclude_unset=True)

    @app.put("/api/setups/{site}", summary="Set a site up")
    async def set_up(who: Installer, site: str, body: Setup, by: str | None = None, dry_run: bool = False,
                     why: Why = "") -> dict[str, Any]:
        """The site's policies, routes and roles, in place of the ones it had, without a restart. They come after what
        is here already, so they can't loosen it. The same setup again changes nothing; ``dry_run`` only checks it.
        202 when it loosens a policy that takes two people: then it waits for the second, and the old one holds."""
        try:
            plan = svc.set_up(site, body, who.named(by, "by"), dry_run=dry_run, only=who.exercises, why=why, by_id=who.id)
            return plan.model_dump(mode="json") | {"warnings": plan.warnings + await svc.unplaced(site, body)}
        except NotTheirs as e:
            raise HTTPException(403, str(e)) from e
        except SetupError as e:
            if who.exercises is not None:  # why can name what is real
                log.warning("%s's setup of %s was refused: %s", who.name, site, e)
                raise HTTPException(409, "this setup doesn't fit what is here already. Helm's log says why") from e
            raise HTTPException(409, str(e)) from e
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @app.delete("/api/setups/{site}", summary="Take a site's setup away")
    async def take_down(who: Installer, site: str, by: str | None = None, why: Why = "") -> dict[str, Any]:
        name = who.named(by, "by")
        try:
            gone = found(lambda: svc.take_down(site, name, only=who.exercises, why=why, by_id=who.id))
            return gone.model_dump(mode="json", exclude_unset=True)
        except NotTheirs as e:
            raise HTTPException(403, str(e)) from e
        except CommandError as e:
            raise HTTPException(409, str(e)) from e

    @app.get("/waiting-changes", summary="What one person asked for and a second has to agree to")
    async def waiting_changes(who: Reader) -> list[dict[str, Any]]:
        """A setup that loosens a policy the site lists under `second_person`. The oldest first."""
        sight = Sight(svc, who.exercises)
        return [w.model_dump(mode="json") for w in svc.waiting_changes() if sight.of(w.site)]

    def answer(fn: Callable[[], WaitingChange]) -> WaitingChange:
        try:
            return fn()
        except LookupError as e:
            raise HTTPException(404, str(e)) from e
        except NotTheirs as e:
            raise HTTPException(403, str(e)) from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/waiting-changes/{change_id}/agree", summary="Want it too. It is made once two people do")
    async def agree(who: Decider, change_id: str, body: AnswerIn) -> dict[str, Any]:
        """For whoever holds the list's `role`, or may change a setup when it names none. 409 for whoever asked, for an agent
        or a service, and when it can't be done any more."""
        by, setup = who.named(body.by, "by"), May.SETUP in who.may
        w = answer(lambda: svc.agree(change_id, by, by_id=who.id, roles=who.roles, setup=setup))
        return {"made": w.needs == 0, "waiting": w.model_dump(mode="json")}

    @app.post("/waiting-changes/{change_id}/turn-down", summary="Say no to it, with why, or take back your own")
    async def turn_down(who: Reader, change_id: str, body: AnswerIn) -> dict[str, Any]:
        if not who.may:
            raise HTTPException(403, "this token may only read")
        by, setup = who.named(body.by, "by"), May.SETUP in who.may
        w = answer(lambda: svc.turn_down(change_id, by, body.why, by_id=who.id, roles=who.roles, setup=setup))
        return w.model_dump(mode="json")

    @app.get("/api/catalog", summary="The actions each interface has")
    async def catalog(who: Reader, target: str | None = Query(None, min_length=1), by: str | None = None) -> list[dict[str, Any]]:
        """Every action in the catalog. With ``target``, only those for it, each with what a preview says for whoever asks and
        the values it takes. Changes nothing."""
        if target is None:
            return svc.in_catalog()
        name = who.named(by, "by") if who.name or by else ""
        try:
            return await svc.catalog_for(target, name if May.DECIDE in who.may else "", who.roles)
        except CatalogError as e:
            raise HTTPException(409, str(e)) from e

    @app.post("/commands/preview")
    async def preview(who: Requester, body: PreviewIn) -> dict[str, Any]:
        by = who.name or body.requested_by or "api"
        await Sight(svc, who.exercises).about(who.name, body.target)
        return await svc.preview(body.target, body.action, body.params, requested_by=who.named(by, "requested_by"),
                                 requested_by_id=who.id, case_id=body.case_id)

    @app.post("/commands", status_code=201)
    async def request(who: Requester, body: CommandIn) -> dict[str, Any]:
        by = who.named(body.requested_by, "requested_by")
        only = sorted(svc.exercises()) if body.exercise and who.exercises is None else who.exercises
        await Sight(svc, only).about(who.name if only is who.exercises else "this command", body.target)
        return await call(lambda: svc.request(body.target, body.action, body.params, requested_by=by, requested_by_id=who.id,
                                              reason=body.reason, case_id=body.case_id, correlation=body.correlation,
                                              causation=body.causation, key=body.key, checked=body.checked))

    @app.get("/commands")
    async def commands(who: Reader, state: CommandState | None = None, target: str | None = None,
                       owner: str | None = None, key: str | None = None,
                       project: Project = None, limit: int = Query(100, ge=1, le=1000)) -> list[dict[str, Any]]:
        which: dict[str, Any] = {"state": state, "target": target, "owner": owner, "key": key}
        if who.exercises is not None:
            rows = Sight(svc, who.exercises).commands(limit, **which)
        else:
            rows = ByProject(svc).commands(project, limit, **which) if project else svc.commands(limit=limit, **which)
        return await svc.shown(rows)

    @app.get("/api/cards")
    async def things_cards(who: Reader, entity: str, inside: list[str] = Query([], max_length=1000)) -> dict[str, Any]:  # noqa: B008
        """What to show about one thing, as the cards that every piece offers in one shape: the commands that wait, what is on
        hold, and the commands before. ``inside`` has the ids of the things in it, for what waits or is on hold there."""
        return {"cards": cards.about(Sight(svc, who.exercises), entity, inside)}

    @app.get("/commands/{command_id}")
    async def command(who: Reader, command_id: str, by: str | None = None) -> dict[str, Any]:
        """One command with its audit rows. One that waits says what it is checked for, what stops it now, and why whoever asks
        (the token's person, or ``by``) couldn't approve or reject it."""
        name = who.named(by, "by") if who.name or by else ""
        try:
            [cmd] = await svc.shown([svc.get(command_id)])
            stands = await svc.standing(command_id, name, who.id, who.roles)
        except LookupError as e:
            raise HTTPException(404, str(e)) from e
        if name and stands and May.DECIDE not in who.may:
            stands["refuses"] = dict.fromkeys(("approve", "reject"), "this sign-in may only look")
        return cmd | stands | {"audit": svc.audit.entries(command_id)}

    @app.post("/commands/{command_id}/approve")
    async def approve(who: Decider, command_id: str, body: ApproveIn) -> dict[str, Any]:
        """Say yes. A command with ``restart`` takes everyone's own ``checked``."""
        by = who.named(body.by, "by")
        return await call(lambda: svc.approve(command_id, by, body.note, roles=who.roles, by_id=who.id, checked=body.checked))

    @app.post("/commands/{command_id}/reject")
    async def reject(who: Decider, command_id: str, body: DecisionIn) -> dict[str, Any]:
        by = who.named(body.by, "by")
        return await call(lambda: svc.reject(command_id, by, body.note, roles=who.roles, by_id=who.id))

    @app.post("/commands/{command_id}/cancel")
    async def cancel(who: Requester, command_id: str, body: DecisionIn) -> dict[str, Any]:
        by = who.named(body.by, "by")
        return await call(lambda: svc.cancel(command_id, by, who.id))

    @app.post("/commands/{command_id}/reassign")
    async def reassign(who: Requester, command_id: str, body: ReassignIn) -> dict[str, Any]:
        """Give a waiting command to someone else, as when a shift is handed over. Who asked for it doesn't change."""
        by = who.named(body.by, "by")
        return await call(lambda: svc.reassign(command_id, body.to, by, owner=body.owner, handover_id=body.handover_id,
                                               by_id=who.id))

    @app.get("/actions")
    async def actions(who: Reader, target: str = Query(min_length=1), by: str | None = None,
                      case_id: str | None = None) -> list[dict[str, Any]]:
        """What can be asked of one target now, each with what policy says about it for whoever asks. Changes nothing."""
        name = who.named(by, "by") if who.name or by else ""
        return await svc.actions(target, name if May.DECIDE in who.may else "", who.roles, case_id)

    @app.get("/holds")
    async def holds(who: Reader, active: bool = True, project: Project = None,
                    limit: int = Query(100, ge=1, le=1000)) -> list[dict[str, Any]]:
        """What is on hold now, newest first; with ``active=false``, holds that ended too."""
        some = project or who.exercises is not None
        rows = Sight(svc, who.exercises).holds(svc.holds.active() if active else svc.holds.all(MOST if some else limit))
        return await svc.shown_holds((await ByProject(svc).holds(project, rows) if project else rows)[:limit])

    @app.post("/holds", status_code=201)
    async def hold(who: Decider, body: HoldIn) -> dict[str, Any]:
        """Stop a waiting command, or every command to an entity or at a site. Any person may; it needs no reason."""
        by = who.named(body.by, "by")
        await Sight(svc, who.exercises).about(who.name, body.target, body.site, body.command_id)
        return await call(lambda: svc.hold(by, command_id=body.command_id, target=body.target, site=body.site,
                                           for_work=body.for_work, reason=body.reason, by_id=who.id))

    @app.post("/holds/{hold_id}/lift")
    async def lift(who: Decider, hold_id: str, body: LiftIn, response: Response) -> dict[str, Any]:
        """End a hold. It takes a reason, and someone who may approve what it stops. One for work is lifted by whoever placed
        it, or by someone else with ``override``. Where that takes two people, the first gets ``202`` and the hold stays on."""
        by = who.named(body.by, "by")
        out = await call(lambda: svc.lift(hold_id, by, body.reason, override=body.override, roles=who.roles, by_id=who.id))
        response.status_code = 200 if out["lifted_at"] else 202
        return out

    @app.get("/audit")
    async def audit(who: Reader, command: str | None = None, project: Project = None,
                    limit: int = Query(200, ge=1, le=5000)) -> list[dict[str, Any]]:
        return await ByProject(svc).audit(project, limit, command) if project else svc.audit.entries(command, limit)

    @app.get("/audit/verify")
    async def verify(who: Reader) -> dict[str, Any]:
        return svc.audit.verify()

    return app
