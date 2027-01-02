"""``HelmService``: request, preview, approve, reject, hold, cancel and run commands, shared by the API, MCP and CLI.

A command's path: route it to an adapter, find the first policy that matches, check its limits and interlocks, then
wait for approvals (if the policy needs any), check again, and run. Every step goes to the hash-chained audit log
and, through the outbox, to Relay as ``control.<site>.command.*``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import unicodedata
from collections.abc import AsyncIterator, Sequence
from datetime import datetime, timedelta
from fnmatch import fnmatchcase
from typing import Any

from relay import new_id

from .adapters import Adapter, AdapterError, NotKnown, build_adapter
from .audit import AuditLog
from .bus import Bus, Outbox
from .catalog import Catalog, CatalogAction, CatalogError, LatticeTargets, Need, Target, TargetFinder, both
from .config import Config
from .confirm import EVERY, LOOK, clock_s, judge, right, same_clock, seen, when
from .confirm import same as same_value
from .db import Database, dumps, iso, loads, now, parse_time
from .holds import EVERYWHERE, Held, HoldStore, cause, new_hold, on
from .measures import MOST_DAYS, Measures, measure
from .models import (
    ActorKind,
    Approval,
    Asking,
    Check,
    Command,
    CommandState,
    Confirmation,
    ConfirmState,
    Expected,
    Hold,
    Offer,
    Owner,
    Param,
    Restarting,
)
from .policy import Limit, Policies, Policy, Restart, first, narrow, roles_at
from .reach import LatticeNames, LatticeSites, Projects, SiteFinder
from .second_person import LONG, Asked, ChangeStore, SecondPersonConfig, WaitingChange, loosens
from .settings import TOKEN, parse_duration
from .setups import NotTheirs, Plan, Running, Setup, SetupError, SetupStore, Stored, merge, warnings

log = logging.getLogger("helm.service")
BEAT = 10.0  # seconds between two signs that a Helm is still carrying out a command
UNKNOWN = "Helm stopped while this command was running, so it isn't known whether the equipment acted: look before you ask again"
OVERRIDE_WAITS = timedelta(hours=24)  # one person's wish to lift somebody else's hold counts this long
LOST = 60.0  # without a sign for this long, the Helm that was is gone
CHECKED_IN = 1.5  # seconds for all the checks of a command somebody only looks at: a screen waits 3 for the whole answer

HOLD_WAIT = 2.0  # seconds to find out where something is before it is put on hold

DDL = """
CREATE TABLE IF NOT EXISTS helm_commands (
  id      TEXT PRIMARY KEY,
  target  TEXT NOT NULL,
  action  TEXT NOT NULL,
  state   TEXT NOT NULL,
  body    TEXT NOT NULL,
  created TEXT NOT NULL,
  expires TEXT
);
CREATE INDEX IF NOT EXISTS helm_commands_state ON helm_commands (state, created);
CREATE TABLE IF NOT EXISTS helm_unconfirmed (
  command_id TEXT PRIMARY KEY,
  succeeded  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS helm_running (
  command_id TEXT PRIMARY KEY,
  started    TEXT,
  runner     TEXT NOT NULL,
  beat       INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS helm_command_keys (
  requested_by TEXT NOT NULL,
  key          TEXT NOT NULL,
  command_id   TEXT NOT NULL,
  PRIMARY KEY (requested_by, key)
)
"""


class CommandError(ValueError):
    """A request that can't be done as asked: approving your own command, approving twice, a finished command."""


def _one(name: str, other: str) -> bool:
    """Whether two names are one person's. They can be typed, so capitals and spaces don't make two people of one."""
    a, b = (" ".join(unicodedata.normalize("NFKC", n).casefold().split()) for n in (name, other))
    return a == b


def _same(name: str, name_id: str | None, other: str, other_id: str | None) -> bool:
    """Whether two actors are one person: the same name, or the same sign-in under a name since changed."""
    return _one(name, other) or (name_id is not None and name_id == other_id)


class HelmService:
    def __init__(self, cfg: Config, db: Database, bus: Bus, adapters: dict[str, Adapter] | None = None,
                 finder: SiteFinder | None = None, targets: TargetFinder | None = None) -> None:
        self.file = self.cfg = cfg  # what the node's file says, and that with every site's setup added
        self.db = db
        self.bus = bus
        db.script(DDL)
        self._me = new_id()  # this run of Helm: another start is another one
        self._beats: dict[str, tuple[int, float]] = {}  # the last sign seen of each command that runs elsewhere, and when
        self.holds = HoldStore(db)
        self.audit = AuditLog(db)
        self.outbox = Outbox(db, bus, domain="control")
        self.projects = Projects(cfg.lattice.namespace if cfg.lattice else "")
        self.finder = finder or (LatticeSites(cfg.lattice, projects=self.projects) if cfg.lattice else None)
        names = LatticeNames(cfg.lattice, projects=self.projects) if cfg.lattice else None
        self.adapters: dict[str, Adapter] = adapters if adapters is not None else {
            name: build_adapter(name, raw, names) for name, raw in cfg.adapters.items()}
        self.targets = targets or (LatticeTargets(cfg.lattice, projects=self.projects) if cfg.lattice else None)
        self.catalog = Catalog(cfg.catalog)
        for name, adapter in self.adapters.items():
            if taken := sorted(set(cfg.catalog) & set(getattr(adapter, "domains", ()))):
                raise ValueError(f"catalog: adapter {name!r} has actions of its own that start with {taken[0]}, so give the "
                                 "interface another name")
        for r in cfg.routes:
            if r.adapter not in self.adapters:
                raise ValueError(f"route to unknown adapter {r.adapter!r}")
        self.setups = SetupStore(db)
        self.changes = ChangeStore(db, _same)
        self.left_out: dict[str, str]  # a stored setup that no longer fits the file, and why
        self.policies: Policies
        self._read: list[dict[str, Any]] | None = None  # the stored setups this goes by
        self._catch_up()
        self._tasks: list[asyncio.Task[None]] = []
        self._unheard: dict[str, datetime] = {}  # a command Relay was asked about in vain -> since when

    # -- lifecycle -------------------------------------------------------------------------------------------
    async def start(self) -> None:
        self._tasks.append(asyncio.create_task(self.connect(), name="helm-connect"))
        self._tasks.append(asyncio.create_task(self._sweeper(), name="helm-expiry"))
        self._tasks.append(asyncio.create_task(self._watcher(), name="helm-confirm"))

    async def connect(self) -> None:
        await self.bus.start()
        self.outbox.retry(self._still_true)
        self.outbox.start()

    def _still_true(self, kind: str, data: dict[str, Any]) -> bool:
        """Whether an event that was refused can still go out at a start. A request that was waiting for approval can't
        once it has run, was decided or ran out of time: it would page someone to approve it."""
        if kind != "control.command.requested" or data.get("state") != CommandState.PENDING:
            return True
        cmd = self.get(data["command_id"])
        return cmd.state is CommandState.PENDING and (cmd.expires is None or cmd.expires > now())

    async def _sweeper(self) -> None:
        every = parse_duration(self.cfg.sweep).total_seconds()
        while True:
            await asyncio.sleep(every)
            with contextlib.suppress(Exception):
                self.expire()
            try:
                self.lapse()
            except Exception:
                log.exception("could not let go of changes that nobody answered")
            try:
                self.settle_lost()
            except Exception:
                log.exception("could not look for commands whose Helm stopped")

    async def _watcher(self) -> None:
        while True:
            await asyncio.sleep(EVERY)
            try:
                await self.confirm()
            except Exception:
                log.exception("could not check whether commands took effect")

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        await self.outbox.stop()
        await self.bus.close()

    def health(self) -> dict[str, Any]:
        """Not ok when an event was refused by its check, so nobody heard it, nor when a site's setup is left out: its
        commands are refused, or go by another policy."""
        self._catch_up()
        n = self.outbox.refused()
        wrong = [f"{n} event{'s' if n > 1 else ''} refused before reaching Relay; see the log, fix it and restart"] if n else []
        wrong += [f"{site}'s setup is left out: {why}" for site, why in self.left_out.items()]
        out: dict[str, Any] = {"ok": not wrong, "site": self.cfg.site, "relay": self.bus.connected}
        if wrong:
            out["detail"] = "; ".join(wrong)
        return out

    def info(self) -> dict[str, Any]:
        self._catch_up()
        return {"site": self.cfg.site, "relay": self.cfg.relay.enabled, "connected": self.bus.connected,
                "holds": len(self.holds.active()),
                "unsent_events": self.outbox.unsent(), "refused_events": self.outbox.refused(),
                "policies": [p.name for p in self.policies.policies],
                "adapters": sorted(self.adapters), "setups": [r["site"] for r in self.setups.rows()],
                "audit": self.audit.verify()}

    # -- what each site adds ---------------------------------------------------------------------------------
    def _run_by(self, setups: dict[str, Setup]) -> Running:
        return Running(merge(self.file, setups, list(self.adapters), frozenset(self.projects.others)), self.bus, self.finder)

    def _catch_up(self) -> None:
        """Go by the setups as they are stored now. Another Helm on this database, such as ``helm mcp`` beside ``helm serve``,
        can have changed one, so this comes before anything is decided."""
        rows = self.setups.rows()
        if rows == self._read:
            return
        # also of a setup that is left out: the node's own rules must not decide for its site meanwhile
        self.projects.others = {str(r["site"]): str(ns) for r in rows
                                if (ns := r["body"].get("namespace")) and ns != self.projects.own}
        real = {str(r["body"].get("namespace")) for r in rows if not r["body"].get("exercise")}
        self.projects.unreal = {str(r["body"].get("namespace")) for r in rows} - real
        self.projects.places = {str(r["site"]): str(p) for r in rows if (p := r["body"].get("place"))}
        sound, left = self._sound(rows)
        self.projects.hierarchies = {str(s.namespace): s.hierarchy for s in sound.values() if s.hierarchy}
        run = self._run_by(sound)
        self.cfg, self.policies, self.left_out, self._read = run.cfg, run.policies, left, rows
        for site, why in left.items():
            log.error("%s's setup is left out: %s", site, why)

    def in_force(self) -> list[Policy]:
        """Every policy, those the sites added included."""
        self._catch_up()
        return self.policies.policies

    def _sound(self, rows: list[dict[str, Any]]) -> tuple[dict[str, Setup], dict[str, str]]:
        """The stored setups that fit the file and each other, and why each of the rest doesn't."""
        out: dict[str, Setup] = {}
        left: dict[str, str] = {}
        for r in rows:
            try:
                setup = Setup.model_validate(r["body"])
                self._run_by(out | {r["site"]: setup})
                out[r["site"]] = setup
            except ValueError as e:
                left[r["site"]] = str(e)
        return out, left

    def setup(self, site: str) -> Stored:
        for s in self.setups.all():
            if s.site == site:
                return s
        raise LookupError(f"no setup for site {site!r}")

    def _for_exercise(self, site: str, only: list[str] | None, wanted: Setup | None = None) -> None:
        """Refuse whoever is for exercises, ``only`` at some sites, anything but the setup of an exercise at one of those."""
        if only is None:
            return
        if site not in only:
            raise NotTheirs(f"this token is for the exercises at {', '.join(only)}, not for {site}")
        is_now = next((s.setup for s in self.setups.all() if s.site == site), None)
        if not all(s.exercise for s in (wanted, is_now) if s is not None):
            raise NotTheirs(f"this token is for exercises, and this setup of {site} isn't one's")
        looks = {str(s) for p in (wanted.policies if wanted else ()) for i in p.interlocks if (s := i.get("site"))}
        if others := sorted(looks - set(only)):
            raise NotTheirs(f"this token is for exercises, and an interlock looks at {', '.join(others)}")
        if who := sorted(p for p in (wanted.roles if wanted else ()) if site not in (self._only_at(p) or ())):
            raise NotTheirs(f"this token is for exercises, and {', '.join(who)} can be real: a caller made up for {site} says "
                            "exercises in http.callers")

    def set_up(self, site: str, setup: Setup, by: str, *, dry_run: bool = False, only: list[str] | None = None, why: str = "",
               by_id: str | None = None, agreed: WaitingChange | None = None) -> Plan:
        """Put a site's setup to work, in place of the one it had. The same one again changes nothing. ``dry_run``
        checks it against everything else here and says what it would do. ``only`` has the sites of a caller for exercises.
        One that loosens a policy that takes two people raises ``Asked``, and waits (:mod:`helm.second_person`)."""
        if not TOKEN.match(site):
            raise ValueError(f"site {site!r} must be lowercase letters, digits, '-' or '_'")
        with self.db.transaction():
            self._for_exercise(site, only, setup)
            rows = self.setups.rows()
            sound, _ = self._sound([r for r in rows if r["site"] != site])
            wanted = sound | {site: setup}
            run = self._run_by({s: wanted[s] for s in dict.fromkeys([*(r["site"] for r in rows), site]) if s in wanted})
            body, had = loads(dumps(setup.stored())), next((r["body"] for r in rows if r["site"] == site), None)
            changed = body != had
            self._stands_in(site, body, had, rows)
            lists = self._file_lists(site, body)
            does = loosens(had, body, site, lists, self.file.policies, self._usual(site)) if changed else []
            plan = Plan(site=site, changed=changed, names=setup.names(),
                        warnings=warnings(run.cfg, setup, site, self.finder is not None))
            if dry_run:
                plan.warnings += [f"it takes two people, so it would wait for a second one: {'; '.join(does)}"] if does else []
                return plan
            waits = self._second(site, body, had, does, by, by_id, why, only, agreed)
            if changed and waits is None:
                self.setups.put(site, setup, by)
                self._setup_event("changed", site, by, setup, agreed)
        if waits:
            raise Asked(waits)
        self._catch_up()
        return plan

    async def unplaced(self, site: str, setup: Setup) -> list[str]:
        """What Lattice would answer that leaves every command at a site refused, to warn whoever sends its setup."""
        lattice = self.file.lattice
        if self.finder is None or lattice is None:
            return []
        ns = setup.namespace or lattice.namespace
        own = ns == lattice.namespace
        up = lattice.hierarchy if own else setup.hierarchy or self.projects.hierarchies.get(ns)
        wrong = await self.finder.hierarchy_wanted(ns, up)
        where = "lattice.hierarchy in the config file" if own else "hierarchy in the setup"
        out = [f"{wrong}, so every command at {site} is refused: say it as {where}"] if wrong else []
        if lost := await self.finder.place_wanted(ns, site, setup.place):
            out.append(f"{lost}, so every command at {site} is refused: say what the site is there as place in the setup")
        return out

    def take_down(self, site: str, by: str, *, only: list[str] | None = None, why: str = "", by_id: str | None = None,
                  agreed: WaitingChange | None = None) -> Stored:
        """Take away everything a site added. What only its policies allowed is refused again. One that has a policy that takes
        two people waits for the second, since the site could be set up again without it."""
        with self.db.transaction():
            self._for_exercise(site, only)
            gone = self.setup(site)
            had = gone.setup.stored()
            waits = self._second(site, None, had, loosens(had, None, site, self._file_lists(site)), by, by_id, why, only, agreed)
            if waits is None:
                self.setups.remove(site)
                self._setup_event("removed", site, by, gone.setup, agreed)
        if waits:
            raise Asked(waits)
        self._catch_up()
        return gone

    def _setup_event(self, what: str, site: str, by: str, setup: Setup, agreed: WaitingChange | None = None) -> None:
        two = {"agreed_by": agreed.agreed, "why": agreed.why} if agreed else {}
        self.audit.append(f"setup:{site}", by, f"setup_{what}", setup.stored())
        if two:
            self.audit.append(f"setup:{site}", by, "setup_agreed", {"change_id": agreed.id if agreed else None, **two})
        self.outbox.record(f"setup.{what}", f"setup:{site}", {"site": site, "by": by, **setup.names(), **two}, actor=by)

    # -- a second person ---------------------------------------------------------------------------------------
    def _file_lists(self, site: str, body: dict[str, Any] | None = None) -> SecondPersonConfig | None:
        """What the node's file lists, which counts at every site but an exercise that doesn't become real by ``body``."""
        real = site not in self.exercises() or body is not None and not body.get("exercise")
        return self.file.second_person if real else None

    def _usual(self, site: str) -> dict[str, str]:
        """Where a site is in Lattice when its setup doesn't say."""
        return {"namespace": self.projects.own, "place": f"{self.file.lattice.scheme if self.file.lattice else 'site'}={site}"}

    def _stands_in(self, site: str, body: dict[str, Any], had: dict[str, Any] | None, rows: list[dict[str, Any]]) -> None:
        """Refuse a setup that says it is the place of another site, whose targets would then go by its rules instead of those
        that take two people there, or that says how that site is found."""

        def at(name: str, b: dict[str, Any]) -> tuple[str, str]:
            usual = self._usual(name)
            return b.get("namespace") or usual["namespace"], b.get("place") or usual["place"]

        listed = {p.match.site for p in self.file.policies if p.match.site and self.file.second_person.has(p.name)}
        for r in [*rows, *({"site": s, "body": {}} for s in sorted(listed - {r["site"] for r in rows}))]:
            b = r["body"]
            lists = [b.get("second_person") or {}, self.file.second_person.model_dump() if not b.get("exercise") else {}]
            if r["site"] == site or not any(x.get("policies") for x in lists):
                continue
            if at(site, body) == at(r["site"], b) and (had is None or at(site, had) != at(site, body)):
                raise SetupError(f"{site}'s place is {r['site']}'s, which has policies that take two people to loosen")
            up = body.get("hierarchy")
            if up and up != (had or {}).get("hierarchy") and not b.get("hierarchy") and at(site, body)[0] == at(r["site"], b)[0]:
                raise SetupError(f"{site}'s hierarchy would say how {r['site']} is found, which has policies that take two "
                                 f"people to loosen: say it in {r['site']}'s setup first")

    def _second(self, site: str, body: dict[str, Any] | None, had: dict[str, Any] | None, does: list[str], by: str,
                by_id: str | None, why: str, only: list[str] | None, agreed: WaitingChange | None) -> WaitingChange | None:
        """Keep a setup that loosens what takes two people, in the caller's transaction. None when it may go on."""
        if agreed is not None or not does:
            return None
        said = why.strip() or f"Sent by {by}"
        if len(said) > LONG:
            raise CommandError(f"why is at most {LONG} characters")
        old = next((r for r in self.changes.rows() if r["site"] == site), None)
        if old and not _same(by, by_id, old["by"], old["by_id"]):
            raise CommandError(f"{old['by']} asked for a change to this already: answer that one first ({old['title']})")
        if old and ((loads(old["setup"]) if old["setup"] else None, loads(old["was"]), loads(old["does"]), old["why"])
                    == (body, had, does, said)):
            return self.changes.shown(old)
        if old:  # something else instead
            self._change_event("withdrawn", self.changes.shown(old), by)
        # the file's comes first, so that no setup says who agrees to what the file lists
        lists = [self._file_lists(site, body), SecondPersonConfig.model_validate((had or {}).get("second_person") or {})]
        role = next((x.role for x in lists if x and x.policies and x.role), None)
        w = self.changes.shown(self.changes.add(site, body, had, does, by, by_id, said, role, only))
        self._change_event("asked", w, by)
        return w

    def _change_event(self, what: str, w: WaitingChange, by: str, **more: Any) -> None:
        about = {"change_id": w.id, "title": w.title, "asked_by": w.by, "why": w.why, "agreed_by": w.agreed, "needs": w.needs}
        about |= more
        self.audit.append(f"setup:{w.site}", by, f"change_{what}", about | {"does": w.does})
        data = {"site": w.site, "by": by, "lapses": iso(w.lapses), **about} | ({"role": w.role} if w.role else {})
        self.outbox.record(f"setup_change.{what}", w.id, data, correlation=w.id, actor=by)

    def waiting_changes(self) -> list[WaitingChange]:
        """The setups that wait for a second person, the oldest first."""
        return [self.changes.shown(r) for r in self.changes.rows()]

    def _may_answer(self, w: WaitingChange, by: str, by_id: str | None, roles: list[str] | None, setup: bool) -> None:
        self._person(by, "answer", "a change")
        self._keep_apart(by, by_id, w.site, f"{w.site}'s setup")
        if w.role and w.role not in roles_at(roles if roles is not None else self.roles_of(by), w.site):
            raise CommandError(f"only whoever is {w.role} at {w.site} may answer this, and {by} isn't")
        if not w.role and not setup:
            raise CommandError(f"only whoever may change a setup may answer this, and {by} may not")

    def agree(self, change_id: str, by: str, *, by_id: str | None = None, roles: list[str] | None = None,
              setup: bool = False) -> WaitingChange:
        """Want a change too. It is made once two people do."""
        self._catch_up()
        with self.db.transaction():
            r = self.changes.get(change_id)
            w = self.changes.shown(r)
            self._may_answer(w, by, by_id, roles, setup)
            agreed = loads(r["agreed"])
            if any(_same(by, by_id, n, i) for n, i in [(r["by"], r["by_id"]), *((a["by"], a["by_id"]) for a in agreed)]):
                raise CommandError("somebody else has to agree: you want this already")
            if loads(r["was"]) != next((s["body"] for s in self.setups.rows() if s["site"] == w.site), None):
                raise CommandError(f"{w.site}'s setup was changed since this was asked for, and this would undo that: ask again")
            r = r | {"agreed": dumps([*agreed, {"by": by, "by_id": by_id}])}
            w = self.changes.shown(r)
            if w.needs:
                self.changes.agree(r)
            elif not self.changes.drop(w.id):
                raise LookupError(f"no change {change_id!r} is waiting: it was answered meanwhile")
            self._change_event("agreed", w, by)
            if w.needs == 0:
                only = loads(r["only_at"]) if r["only_at"] else None
                if r["setup"] is None:
                    self.take_down(w.site, w.by, only=only, agreed=w)
                else:
                    self.set_up(w.site, Setup.model_validate(loads(r["setup"])), w.by, only=only, agreed=w)
        self._catch_up()
        return w

    def turn_down(self, change_id: str, by: str, why: str = "", *, by_id: str | None = None, roles: list[str] | None = None,
                  setup: bool = False) -> WaitingChange:
        """Say no to a change, with why. Whoever asked takes it back without one."""
        with self.db.transaction():
            r = self.changes.get(change_id)
            w, own = self.changes.shown(r), _same(by, by_id, r["by"], r["by_id"])
            if not own:
                self._may_answer(w, by, by_id, roles, setup)
                if not why.strip():
                    raise CommandError("say why: whoever asked has to know")
            if len(why) > LONG:
                raise CommandError(f"why is at most {LONG} characters")
            if not self.changes.drop(w.id):
                raise LookupError(f"no change {change_id!r} is waiting: it was answered meanwhile")
            self._change_event("withdrawn" if own else "turned_down", w, by, **({"answer": why.strip()} if why.strip() else {}))
        return w

    def lapse(self, at: datetime | None = None) -> None:
        """Drop the changes that nobody answered in time."""
        for r in self.changes.late(at or now()):
            with self.db.transaction():
                if self.changes.drop(r["id"]):
                    self._change_event("lapsed", self.changes.shown(r), "helm")

    # -- storage ---------------------------------------------------------------------------------------------
    def _save(self, cmd: Command, *, new: bool = False) -> None:
        cmd.updated = now()
        body = dumps(cmd.model_dump(mode="json"))
        if new:
            self.db.execute("INSERT INTO helm_commands (id, target, action, state, body, created, expires) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (cmd.id, cmd.target, cmd.action, cmd.state.value, body, iso(cmd.created), iso(cmd.expires)))
        else:
            self.db.execute("UPDATE helm_commands SET state = ?, body = ? WHERE id = ?", (cmd.state.value, body, cmd.id))

    def get(self, command_id: str) -> Command:
        r = self.db.one("SELECT body FROM helm_commands WHERE id = ?", (command_id,))
        if r is None:
            raise LookupError(f"no command {command_id!r}")
        return Command.model_validate(loads(r["body"]))

    def commands(self, state: CommandState | None = None, target: str | None = None, limit: int = 100,
                 owner: str | None = None, key: str | None = None) -> list[Command]:
        sql, args = "SELECT body FROM helm_commands WHERE 1=1", []
        if key:
            sql += " AND id IN (SELECT command_id FROM helm_command_keys WHERE key = ?)"
            args.append(key)
        if state:
            sql += " AND state = ?"
            args.append(state.value)
        if target:
            sql += " AND target = ?"
            args.append(target)
        if owner is not None:  # in the body only, so the limit is counted here
            rows = self.db.query(sql + " ORDER BY created DESC", args)
            return [c for r in rows if _one((c := Command.model_validate(loads(r["body"]))).owner, owner)][:limit]
        rows = self.db.query(sql + " ORDER BY created DESC LIMIT ?", [*args, limit])
        return [Command.model_validate(loads(r["body"])) for r in rows]

    def measures(self, days: int = 7) -> Measures:
        """How the commands asked for in the last ``days`` went."""
        if not 1 <= days <= MOST_DAYS:
            raise CommandError(f"days is from 1 to {MOST_DAYS}")
        until = now()
        rows = self.db.query("SELECT body FROM helm_commands WHERE created >= ?", (iso(until - timedelta(days=days)),))
        return measure((Command.model_validate(loads(r["body"])) for r in rows), self.cfg.site, days, until)

    def roles_of(self, person: str) -> list[str]:
        self._catch_up()
        return self.cfg.roles.get(person, [])

    # -- the path of a command -------------------------------------------------------------------------------
    def _route(self, cmd: Command) -> str | None:
        route, _ = first(self.cfg.routes, cmd)
        return route.adapter if route else None

    @property
    def _by_site(self) -> bool:
        """Whether anything here depends on where a target is: a rule for one site, a role held at one, or another project."""
        roles = [*self.cfg.roles.values(), *(self.cfg.sign_in.roles.values() if self.cfg.sign_in else ())]
        return bool(self._named() or self.projects.others) or any("@" in r for have in roles for r in have)

    async def _site(self, cmd: Command) -> str | None:
        """The site a waiting command is about. One asked for before a rule here was for one site has none of its own."""
        self._catch_up()
        return cmd.site or await self._where(cmd.target)

    def _named(self) -> set[str]:
        """The sites that rules here are for."""
        matches = [p.match for p in self.policies.policies] + [r.match for r in self.cfg.routes]
        return {m.site for m in matches if m.site}

    async def where(self, target: str) -> str | None:
        """The site a target is at, for lists. None when that can't be told now."""
        try:
            return await self._where(target)
        except NotKnown:
            return None

    async def _where(self, target: str) -> str | None:
        """The site a target is at, read again each time. None when nothing here depends on it, or when it can't be told."""
        self._catch_up()
        if not self._by_site:
            return None
        if self.finder is not None:
            return await self._site_of(target, set())
        try:  # with no Lattice to ask, it is only sure when there is one site
            heard = {str(s["site"]) for s in await self.bus.sites()}
        except Exception as e:
            log.warning("can't tell which site %s is at: Relay did not answer (%s)", target, type(e).__name__)
            return None
        return self.cfg.site if heard | await self._sites() == {self.cfg.site} else None

    async def _ours(self, target: str) -> bool:
        """Whether a target whose site isn't known is at least in the node's own project, so that the file's rules may decide."""
        if not self.projects.others:
            return True
        try:
            return self.finder is not None and await self.finder.project_of(target) == self.projects.own
        except Exception as e:
            log.warning("can't tell which project %s is in (%s), so it is refused", target, e or type(e).__name__)
            return False

    async def _evaluate(self, cmd: Command, at: datetime, held: Held | None = None,
                        limited: bool = True) -> tuple[Policy | None, list[str]]:
        self._catch_up()
        reasons = list((held or await self.held(cmd)).reasons)
        if cmd.call is None and self.catalog.covers(cmd.action):  # nothing the catalog didn't look at goes further
            reasons.append(f"{cmd.action} is the catalog's to say now, and it was asked for before that, so ask again")
            return None, reasons
        policy, unsure = first(self.policies.policies, cmd)
        if unsure or first(self.cfg.routes, cmd)[1]:
            why = await self._lost(cmd.target)
            reasons.append(f"can't tell which site {cmd.target} is at{why}, so nor which site's rules it goes by")
            return None, reasons
        if cmd.site is None and not await self._ours(cmd.target):
            why = await self._lost(cmd.target)
            reasons.append(f"can't tell that {cmd.target} is this node's own{why}, so nor whose rules it goes by")
            return None, reasons
        if cmd.adapter is None:
            reasons.append(f"no adapter handles {cmd.action} on {cmd.target}")
        if policy is None:
            reasons.append("no policy allows this command")
            return None, reasons
        reasons += await self.policies.checks(policy, cmd, at, limited)
        if policy.max_per_hour is not None:  # by when each started: one can wait for its approval longer than an hour
            rows = self.db.query("SELECT c.body FROM helm_commands c JOIN helm_audit a ON a.command_id = c.id "
                                 "WHERE c.target = ? AND a.event = 'started' AND a.at >= ?",
                                 (cmd.target, iso(at - timedelta(hours=1))))
            ran = [c.call or c.action for c in (Command.model_validate(loads(r["body"])) for r in rows)]
            if ran.count(cmd.call or cmd.action) >= policy.max_per_hour:  # the same thing done by another name counts too
                reasons.append(f"more than {policy.max_per_hour} per hour on {cmd.target}")
        return policy, reasons

    def _event(self, cmd: Command, event: str, actor: str, eid: str | None = None, causation: str | None = None,
               **detail: Any) -> str:
        self.audit.append(cmd.id, actor, event, detail)
        about: dict[str, Any] = {"command_id": cmd.id, "target": cmd.target, "action": cmd.action, "state": cmd.state.value}
        if cmd.site:  # Relay's subject names only where Helm runs
            about["site"] = cmd.site
        if event == "requested":  # so that nobody is paged to approve what they may not (#99)
            about |= {"requested_by": cmd.requested_by, "own_approval": cmd.own_approval}
            if cmd.restart:
                about |= {"restart": cmd.restart.because, "people": cmd.restart.people}
        return self.outbox.record(f"command.{event}", cmd.id, about | detail, entities=[cmd.target],
                                  correlation=cmd.correlation, actor=actor, eid=eid, causation=causation)

    def _new(self, target: str, action: str, params: dict[str, Any] | None, requested_by: str, reason: str,
             case_id: str | None, correlation: str | None, requested_by_id: str | None = None,
             site: str | None = None, call: str | None = None) -> Command:
        t = now()
        cmd = Command(id=f"cmd_{new_id()}", target=target, action=action, params=dict(params or {}),
                      requested_by=requested_by, requested_by_id=requested_by_id, reason=reason, case_id=case_id,
                      correlation=correlation, site=site, call=call, created=t, updated=t)
        if call or not self.catalog.covers(action):
            cmd.adapter = self._route(cmd)
        return cmd

    async def preview(self, target: str, action: str, params: dict[str, Any] | None = None, *,
                      requested_by: str = "api", requested_by_id: str | None = None,
                      case_id: str | None = None) -> dict[str, Any]:
        """A dry run: what policy applies, what would stop it, and what the adapter would send. Nothing changes."""
        cmd = self._new(target, action, params, requested_by, "", case_id, None, requested_by_id, await self._where(target))
        out = await (self._foresee_catalog(cmd) if self.catalog.covers(action) else self._foresee(cmd))
        self.audit.append(cmd.id, requested_by, "previewed", {"target": target, "action": action,
                                                              "params": cmd.params, "reasons": out["reasons"]}
                          | ({"site": cmd.site} if cmd.site else {})
                          | ({"call": out["call"]} if out.get("call") else {}))
        return out

    async def _foresee(self, cmd: Command) -> dict[str, Any]:
        policy, reasons = await self._evaluate(cmd, now())
        if why := self._apart(cmd.requested_by, cmd.requested_by_id, cmd.site, cmd.target):
            reasons.append(why)
        would: dict[str, Any] | None = None
        expected: Expected | None = None
        if cmd.adapter:
            try:
                would = await self.adapters[cmd.adapter].dry_run(cmd.called())
                expected = self._expected(policy, cmd.params, would)
            except AdapterError as e:
                reasons.append(str(e))
        return {"allowed": not reasons, "reasons": reasons} | await self._takes(policy, cmd) | {
            "adapter": cmd.adapter, "would": would, "expected": expected.model_dump(mode="json") if expected else None}

    async def _takes(self, policy: Policy | None, cmd: Command) -> dict[str, Any]:
        """The approvals that a command would take, for a preview."""
        restart = await self._restarting(policy, cmd)
        return {"policy": policy.name if policy else None,
                "approvals_needed": restart.people if restart else policy.approvals if policy else None,
                "own_approval": bool(policy and not restart and cmd.target in policy.own_approval),
                "restart": restart.model_dump(mode="json") if restart else None}

    # -- starting equipment again ------------------------------------------------------------------------------
    async def _restarting(self, policy: Policy | None, cmd: Command) -> Restarting | None:
        """What it takes, when this starts equipment again after it stopped and its policy says what that takes."""
        if policy is None or policy.restart is None or (because := await self._not_ordinary(policy.restart, cmd)) is None:
            return None
        # an agent or a service can't look whether anybody is at the equipment, so then it is two people who do
        people = max(policy.approvals, 1 if ActorKind.of(cmd.requested_by) is ActorKind.PERSON else 2)
        return Restarting(because=because, checks=[Check(id=k, says=v) for k, v in policy.restart.checks.items()], people=people)

    async def _not_ordinary(self, how: Restart, cmd: Command) -> str | None:
        """Why this isn't an ordinary start. None only when it is known to be one: the last that Helm did to the target, not long
        ago, was to stop it, that was seen to work, and nobody had a hold on it or opened a case since."""
        if cmd.case_id:
            return "a case asks for it"
        because = "Helm isn't what stopped it"
        if not how.ordinary_after:
            return because
        rows = self.db.query("SELECT c.body, a.at FROM helm_audit a JOIN helm_commands c ON c.id = a.command_id "
                             "WHERE a.event = 'started' AND a.at >= ? AND c.id <> ? ORDER BY a.seq DESC",
                             (iso(now() - parse_duration(how.ordinary_within)), cmd.id))
        ran = [(Command.model_validate(loads(r["body"])), str(r["at"])) for r in rows]
        own = next((i for i, (c, _) in enumerate(ran) if c.target == cmd.target), len(ran))
        ran = ran[:own + 1]  # what came before its own last one doesn't matter
        same = await self._one_thing(cmd.target, [c.target for c, _ in ran])
        if None in same:
            return f"Helm can't tell what was done to {cmd.target} by another id"
        last, at = next(((c, at) for (c, at), s in zip(ran, same, strict=True) if s), (None, ""))
        if last is None or last.state is not CommandState.SUCCEEDED or not how.ordinary(last):
            return because
        seen = last.confirmation  # a stop of what stood still already stopped nothing, as after a trip
        if seen is None or seen.state is not ConfirmState.CONFIRMED or seen.already or not (
                seen.was is not None and any(same_value(seen.was, v) for v in how.running)):
            return "Helm didn't see that its stop is what stopped it"
        unreal = cmd.site in self.exercises()
        since = [h for h in self.holds.since(at) if h.only_at in (None, cmd.site)
                 and not (unreal and h.only_at is None and h.site not in (EVERYWHERE, cmd.site))]
        if any(h.site and (cmd.site is None or h.site in (EVERYWHERE, cmd.site)) for h in since):
            return "it was on hold since it was stopped"
        if any(s is not False for s in await self._one_thing(cmd.target, [str(h.target) for h in since if h.target])):
            return "it was on hold since it was stopped"
        work = [str(h.target) for h in since if h.for_work]
        if work and (any(p is not False for p in await self._parts(cmd.target, work))
                     or any(s != "" for s in await self._started_by(cmd.target, work, how.fed_by))):
            return "somebody worked there since it was stopped"
        return None

    async def _one_thing(self, target: str, others: list[str]) -> list[bool | None]:
        """Whether each id is the target's, also since a merge. None when that can't be told."""
        ids = [i for i in dict.fromkeys(others) if i != target]
        said = dict(zip(ids, await self._merged(target, ids), strict=True)) if ids else {}
        return [o == target or said[o] for o in others]

    async def _started_by(self, target: str, worked_on: list[str], fed_by: list[str]) -> list[str | None]:
        """How starting a target would start what each of these is: it is part of the target, or is fed by it. Empty when it
        wouldn't, and None when that can't be told. Asked of Lattice each time."""
        if self.finder is None:
            return [None] * len(worked_on)
        finder = self.finder

        async def one(of: str) -> str | None:
            try:
                is_now, above = await finder.current(target), await finder.above(of)
                if is_now in above:
                    return f"{of} is part of {target}"
                return f"{target} feeds it" if fed_by and is_now in await finder.feeding(of, fed_by) else ""
            except Exception as e:
                log.warning("can't tell what feeds %s (%s), so a hold for work on it stops %s too", of, type(e).__name__, target)
                return None

        return list(await asyncio.gather(*(one(of) for of in worked_on)))

    def _unchecked(self, restart: Restarting, checked: Sequence[str]) -> list[str]:
        return [f"{c.says} ({c.id})" for c in restart.checks if c.id not in checked]

    # -- the catalog -----------------------------------------------------------------------------------------
    async def _resolve(self, cmd: Command, thing: Target | None = None) -> tuple[CatalogAction, Target]:
        """What the catalog says of a command's action, and what Lattice says of its target. Gives the command its call and its
        adapter. ``CatalogError`` when there is no such action for that target."""
        found = self.catalog.find(cmd.action)
        thing = thing or await self._look_up(cmd.target)
        cmd.call = self.catalog.call(cmd.action, thing)
        cmd.adapter = self._route(cmd)
        return found, thing

    async def _still(self, cmd: Command) -> list[str]:
        """Why the catalog would not have a waiting command now as it was asked for."""
        if cmd.call is None:
            return []  # ``_evaluate`` refuses one that the catalog has taken over since
        if not self.catalog.covers(cmd.action):
            return [f"{cmd.action} is not in the catalog now, so ask again"]
        now = cmd.model_copy()
        try:
            found, thing = await self._resolve(now)
        except CatalogError as e:
            return [str(e)]
        if now.call != cmd.call:  # a yes to the one is not a yes to the other
            return [f"{cmd.action} calls {now.call} there now, not {cmd.call}, so ask again"]
        return found.misfits(cmd.params) + await self._unmet(cmd.action, found, thing)

    async def _look_up(self, target: str) -> Target:
        if self.targets is None:
            raise CatalogError("there is no lattice in the config to ask what it can do")
        return await self.targets.look_up(target)

    async def _unmet(self, action: str, found: CatalogAction, thing: Target) -> list[str]:
        """The preconditions that don't hold now. One that can't be read doesn't."""
        async def lacks(need: Need) -> str | None:
            by = thing.gives(action.partition(".")[0], need.signal)
            if by is None:
                return f"Lattice has no one thing that gives it for {thing.name or thing.id}"
            try:
                states = await asyncio.wait_for(self.bus.state(by), LOOK)
                value = seen(states or [], Expected())
                if value is None:
                    return "Relay has no one last value of it"
                if (quality := value.get("quality")) != "good":  # uncertain is an old value, or one from a source that is away
                    return f"its last value, {value['value']}, is {quality or 'of no known quality'}"
                return None if any(same_value(value["value"], v) for v in need.is_) else f"it is {value['value']}"
            except Exception as e:  # nor may an answer that makes no sense pass for a yes
                return f"Relay did not answer ({type(e).__name__})"

        said = await asyncio.gather(*(lacks(n) for n in found.needs))
        return [f"{action} needs {n.signal} to be {' or '.join(map(str, n.is_))}, and {why}"
                for n, why in zip(found.needs, said, strict=True) if why]

    async def _not_for(self, cmd: Command, why: str) -> dict[str, Any]:
        """The preview of a catalog action that has no call here."""
        return {"allowed": False, "reasons": [*(await self.held(cmd)).reasons, why], "policy": None, "approvals_needed": None,
                "own_approval": False, "restart": None, "adapter": None, "would": None, "expected": None, "call": None}

    def _effect(self, policy: Policy | None, cmd: Command, found: CatalogAction, thing: Target,
                adapters: Expected | None) -> Expected | None:
        """What should be seen: the policy's own witness, or else the catalog's signal, or else what the adapter expects."""
        want = found.confirm
        if want is None or policy is None or not policy.confirm or policy.confirm.component:
            return adapters
        by = thing.gives(cmd.action.partition(".")[0], want.signal)
        if by is None or (adapters and adapters.attributes is not None):  # a signal is a value, and that is none
            return adapters
        # on the target itself, the adapter knows which of its values is meant
        ref = adapters.ref if adapters and by == cmd.target else None
        return Expected(value=cmd.params.get(want.param) if want.param else want.value, ref=ref, entity=by, signal=want.signal,
                        tolerance=policy.confirm.tolerance or want.tolerance)

    async def _foresee_catalog(self, cmd: Command, thing: Target | None = None) -> dict[str, Any]:
        """A preview of a catalog action: what a preview says of its call, with what the catalog asks besides."""
        try:
            found, thing = await self._resolve(cmd, thing)
        except CatalogError as e:
            return await self._not_for(cmd, str(e))
        wrong = found.misfits(cmd.params) + await self._unmet(cmd.action, found, thing)
        out = await self._foresee(cmd)
        policy, _ = first(self.policies.policies, cmd)
        reasons = list(dict.fromkeys([*out["reasons"], *wrong]))  # the policy may say that the same value is missing
        adapters = Expected.model_validate(out["expected"]) if out["expected"] else None
        expected = self._effect(policy, cmd, found, thing, adapters)
        return out | {"allowed": not reasons, "reasons": reasons, "call": cmd.call,
                      "expected": expected.model_dump(mode="json") if expected else None}

    def in_catalog(self) -> list[dict[str, Any]]:
        """Every action the catalog has, as it is configured."""
        return [{"action": f"{name}.{verb}", "interface": name, "interface_label": spec.label or name}
                | act.model_dump(mode="json", by_alias=True) | {"label": act.label or verb}
                for name, spec in self.catalog.interfaces.items() for verb, act in spec.actions.items()]

    async def catalog_for(self, target: str, by: str = "", roles: list[str] | None = None) -> list[dict[str, Any]]:
        """The catalog's actions for one target, each with what a preview says of it for ``by`` and the values it takes. Nothing
        changes, and nothing goes in the audit log. ``CatalogError`` when Lattice can't say what the target is."""
        inside = ("would", "adapter", "call")  # the preview's to say: they name what is in the house
        return [{k: v for k, v in a.items() if k not in inside} for a in await self._from_catalog(target, by, roles)]

    async def _from_catalog(self, target: str, by: str, roles: list[str] | None,
                            case_id: str | None = None) -> list[dict[str, Any]]:
        if not self.catalog.interfaces:
            return []
        thing, site = await self._look_up(target), await self._where(target)
        have = roles_at(roles if roles is not None else self.roles_of(by), site)
        person = bool(by.strip()) and ActorKind.of(by) is ActorKind.PERSON

        async def one(action: str, verb: str, act: CatalogAction) -> dict[str, Any]:
            cmd = self._new(target, action, None, "api", "", case_id, None, site=site)
            said = await (self._ask_catalog(cmd, act, thing) if act.params else self._foresee_catalog(cmd, thing))
            policy = next((p for p in self.policies.policies if p.name == said["policy"]), None)
            said["own_approval"] = said["own_approval"] and person and bool(policy and have & set(policy.approvers))
            return {"action": action, "label": act.label or verb, "description": act.description, "params": []} | said

        # side by side: each may wait for Relay, and someone is looking at a page meanwhile
        return list(await asyncio.gather(*(
            one(f"{name}.{verb}", verb, act) for name, spec in self.catalog.interfaces.items() if name in thing.interfaces
            for verb, act in spec.actions.items())))

    async def _ask_catalog(self, cmd: Command, act: CatalogAction, thing: Target) -> dict[str, Any]:
        """As ``_ask``, for a catalog action that takes values: what is in its way whatever they are, and what they may be."""
        try:
            await self._resolve(cmd, thing)
        except CatalogError as e:
            return await self._not_for(cmd, str(e))
        policy, _ = first(self.policies.policies, cmd)
        limits = policy.limits if policy else {}
        # one it can do without is left out when the policy doesn't list it or allows no value of it, since it would be refused
        takes = {n: spec for n, spec in act.params.items() if policy is None or spec.required or (
            n in limits and (limits[n].required or both(spec, limits[n])[0]))}
        out = await self._ask(cmd, Offer(action=cmd.action, params=[
            Param(name=n, min=spec.min, max=spec.max, unit=spec.unit) for n, spec in takes.items()]))
        reasons = out["reasons"] + await self._unmet(cmd.action, act, thing)
        for p, (name, spec) in zip(out["params"], takes.items(), strict=True):
            lim = limits.get(name) or Limit()
            some, p["allowed"] = both(spec, lim)
            if not some:
                reasons.append(f"the policy allows no {name} that it can be set to")
            p |= {"label": spec.label or name, "type": spec.type, "required": spec.required or lim.required}
        return out | {"allowed": not reasons, "reasons": list(dict.fromkeys(reasons)), "adapter": cmd.adapter, "call": cmd.call}

    async def _ask(self, cmd: Command, offer: Offer) -> dict[str, Any]:
        """What a preview would say of an action that still needs its values, and what those may be."""
        policy, reasons = await self._evaluate(cmd, now(), limited=False)
        params, why = narrow(policy, offer.params) if policy else (offer.params, [])
        reasons += why if offer.why_not is None else [offer.why_not]
        return {"allowed": not reasons, "reasons": reasons} | await self._takes(policy, cmd) | {
                "expected": None, "params": [p.model_dump(mode="json") for p in params]}

    async def actions(self, target: str, by: str = "", roles: list[str] | None = None,
                      case_id: str | None = None) -> list[dict[str, Any]]:
        """What ``by`` can ask of one target: the actions its adapter offers that a policy covers, each with what a preview
        says. ``own_approval`` is whether their own yes would count, so it is false for an agent, for someone without the role
        and when nobody is named. A target no adapter knows has none. What the catalog has a name for is listed by that name,
        with only the values that are needed. ``case_id`` is the case it would be asked for from.
        Nothing changes, and nothing goes in the audit log."""
        site = await self._where(target)
        have = roles_at(roles if roles is not None else self.roles_of(by), site)
        person = bool(by.strip()) and ActorKind.of(by) is ActorKind.PERSON
        offered: dict[str, dict[str, Offer]] = {}  # adapter -> what it offers; one that doesn't know the target isn't here
        for name, adapter in self.adapters.items():
            with contextlib.suppress(AdapterError):
                found = await adapter.offers(target) if hasattr(adapter, "offers") else []
                offered[name] = {o.action: o for o in (o if isinstance(o, Offer) else Offer(action=o) for o in found)}
        out, named, unsaid = [], set(), ""
        try:
            listed = await self._from_catalog(target, by, roles, case_id)
        except CatalogError as e:
            listed, unsaid = [], str(e)
        for a in listed:
            if a["policy"] is None or a["adapter"] not in offered:
                continue
            if (row := self._as_offered(a, offered[a["adapter"]].get(a["call"]))) is not None:
                named.add(a["call"])
                out.append(row)
            elif self.catalog.needs(a["call"]):  # nor may the adapter's own stand in for it, without what it needs first
                named.add(a["call"])
        for name, offers in offered.items():
            for offer in offers.values():
                if offer.action in named:
                    continue
                cmd = self._new(target, offer.action, None, "api", "", case_id, None, site=site)
                policy, unsure = first(self.policies.policies, cmd)
                lost = unsure or first(self.cfg.routes, cmd)[1]  # listed, so whoever looks sees why it can't be asked for
                if not lost and (policy is None or self._route(cmd) != name):
                    continue
                seen = await self._foresee(cmd) if not offer.params and offer.why_not is None else await self._ask(cmd, offer)
                seen["own_approval"] = seen["own_approval"] and person and bool(policy and have & set(policy.approvers))
                if unsaid and self.catalog.needs(offer.action):  # no button for it just when what it needs can't be known
                    seen |= {"allowed": False, "reasons": [*seen["reasons"], unsaid]}
                # what would be sent, and through what, is the preview's to say: it names addresses inside the house
                said = {k: v for k, v in seen.items() if k not in ("would", "adapter")}
                out.append({"action": offer.action, "params": []} | said)
        return out

    @staticmethod
    def _as_offered(a: dict[str, Any], offer: Offer | None) -> dict[str, Any] | None:
        """A catalog action for a form: the values it can't do without, as the equipment takes them now if its adapter says so.
        None when a form can't ask for them."""
        params = []
        for p in a["params"]:
            if p["required"]:
                if p["allowed"] is None and p["type"] == "text":
                    return None  # a form asks for a number or a choice
                params.append(p | ({"allowed": [True, False]} if p["allowed"] is None and p["type"] == "boolean" else {}))
        reasons = list(a["reasons"])
        if offer and offer.why_not is not None:
            reasons.append(offer.why_not)
        elif offer and offer.params:
            takes = {p.name: p for p in offer.params}
            if takes.keys() != {p["name"] for p in params}:
                reasons.append(f"it takes {' and '.join(takes)} as it is now")
            for p in params:
                if (has := takes.get(p["name"])) is None:
                    continue
                lows, highs = [x for x in (p["min"], has.min) if x is not None], [x for x in (p["max"], has.max) if x is not None]
                p |= {"min": max(lows, default=None), "max": min(highs, default=None), "now": has.now, "step": has.step,
                      "unit": p["unit"] or has.unit}
                if p["allowed"] is not None:
                    p["allowed"] = [v for v in p["allowed"] if not Limit(min=has.min, max=has.max).wrong(p["name"], v)]
                if p["allowed"] == [] or (lows and highs and max(lows) > min(highs)):
                    reasons.append(f"the equipment takes no {p['name']} that is allowed")
        said = {k: v for k, v in a.items() if k not in ("would", "adapter", "call")}
        return said | {"params": params, "allowed": not reasons, "reasons": list(dict.fromkeys(reasons))}

    def _asked(self, requested_by: str, key: str) -> Command | None:
        """The command someone asked for with a key, if they did."""
        r = self.db.one("SELECT command_id FROM helm_command_keys WHERE requested_by = ? AND key = ?", (requested_by, key))
        return self.get(r["command_id"]) if r else None

    @staticmethod
    def _again(cmd: Command, target: str, action: str, params: dict[str, Any] | None) -> Command:
        if (cmd.target, cmd.action, cmd.params) != (target, action, dict(params or {})):
            raise CommandError(f"that key was used for another command, {cmd.action} on {cmd.target} ({cmd.id})")
        return cmd

    async def request(self, target: str, action: str, params: dict[str, Any] | None = None, *, requested_by: str,
                      reason: str = "", case_id: str | None = None, correlation: str | None = None,
                      causation: str | None = None, requested_by_id: str | None = None, key: str | None = None,
                      checked: Sequence[str] = ()) -> Command:
        """Ask for a command. It runs at once if its policy needs no approvals, else waits as ``pending``.

        ``key`` makes asking again safe: whoever asks a second time with the same one gets the command they have, whatever
        became of it, and no other is made.

        ``checked`` has the checks that a person who starts equipment again has made, by id (see ``Restart``).

        ``causation`` is the id of the message that directly caused the request (say, the Dispatch event a step
        acted on); a person's own request has none."""
        if key and (had := self._asked(requested_by, key)):
            if self._made_up(requested_by, requested_by_id):
                self._keep_apart(requested_by, requested_by_id, had.site, had.id)
            return self._again(had, target, action, params)
        cmd = self._new(target, action, params, requested_by, reason, case_id, correlation, requested_by_id,
                        await self._where(target))
        cmd.key = key
        at = cmd.created
        listed: tuple[CatalogAction, Target] | None = None
        try:
            if self.catalog.covers(action):
                listed = await self._resolve(cmd)
            policy, reasons = await self._evaluate(cmd, at)
        except CatalogError as e:
            policy, reasons = None, [*(await self.held(cmd)).reasons, str(e)]
        if why := self._apart(requested_by, requested_by_id, cmd.site, target):
            reasons.append(why)
        if cmd.adapter:
            try:
                would = await self.adapters[cmd.adapter].dry_run(cmd.called()) or {}
                found = would.get("acts_on")
                cmd.acts_on = None if found is None else str(found)
                cmd.expected = self._expected(policy, cmd.params, would)
            except AdapterError as e:
                reasons.append(str(e))
        if listed:
            reasons = list(dict.fromkeys([*reasons, *listed[0].misfits(cmd.params), *await self._unmet(action, *listed)]))
            cmd.expected = self._effect(policy, cmd, *listed, cmd.expected)
        if policy:
            cmd.policy, cmd.approvals_needed, cmd.approvers = policy.name, policy.approvals, list(policy.approvers)
            cmd.own_approval = target in policy.own_approval
            if restart := await self._restarting(policy, cmd):
                cmd.restart, cmd.approvals_needed, cmd.own_approval = restart, restart.people, False
                cmd.checked = [c.id for c in restart.checks if c.id in checked]
                if not reason.strip():
                    reasons.append("this starts it again, so say why it stopped and what was done about it")
                if ActorKind.of(requested_by) is ActorKind.PERSON and (left := self._unchecked(restart, checked)):
                    reasons.append(f"this starts it again, so check first and say so: {'; '.join(left)}")
            cmd.expires = at + parse_duration(policy.expires)
        # The correlation rule: a request caused by a case carries the case's correlation; one that nothing caused
        # starts a chain from its own requested event, so approved, running and done all carry it.
        first = str(new_id())
        if cmd.correlation is None:
            cmd.correlation = first
        with self.db.transaction():
            if key and not self.db.execute(  # the first of two asked at once is the one
                "INSERT INTO helm_command_keys (requested_by, key, command_id) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                (requested_by, key, cmd.id)):
                first_one = self._asked(requested_by, key)
                assert first_one is not None
                return self._again(first_one, target, action, params)
            cmd.state = CommandState.BLOCKED if reasons else CommandState.PENDING
            cmd.reasons = reasons
            self._save(cmd, new=True)
            self._event(cmd, "requested", requested_by, eid=first, causation=causation, params=cmd.params, reason=reason,
                        policy=cmd.policy, acts_on=cmd.acts_on, **({"call": cmd.call} if cmd.call else {}),
                        **({"checked": cmd.checked} if cmd.restart else {}))
            if reasons:
                self._event(cmd, "blocked", "helm", reasons=reasons)
        if not reasons and cmd.approvals_needed == 0:
            return await self._run(cmd, "helm", first)
        return self.get(cmd.id)

    def _lock(self, command_id: str) -> bool:
        """Lock a command that is still pending until the transaction ends, so that another Helm on the same database
        can't decide it meanwhile. False if it isn't pending."""
        return bool(self.db.execute("UPDATE helm_commands SET state = state WHERE id = ? AND state = 'pending'",
                                    (command_id,)))

    def _pending(self, command_id: str) -> Command:
        """A command to decide on, locked. Call it inside the transaction that saves the decision."""
        locked = self._lock(command_id)
        cmd = self.get(command_id)
        if not locked:
            raise CommandError(f"command {command_id} is {cmd.state.value}")
        return cmd

    @staticmethod
    def _person(by: str, verb: str, what: str = "a command") -> None:
        """Agents and services may preview and request, never decide, whatever the policy says."""
        if not by.strip():
            raise CommandError(f"a person's name is needed to {verb} {what}")
        if (kind := ActorKind.of(by)) is not ActorKind.PERSON:
            raise CommandError(f"{by} is {'an agent' if kind is ActorKind.AGENT else 'a service'}, "
                               f"and only a person can {verb} {what}")

    def _may_approve(self, cmd: Command, by: str, by_id: str | None, roles: list[str] | None, site: str | None) -> None:
        """Refuse whoever could never approve this command, saying why."""
        self._keep_apart(by, by_id, site, cmd.target)
        own = _same(by, by_id, cmd.requested_by, cmd.requested_by_id)
        if own and not cmd.own_approval:
            raise CommandError("the requester can't approve their own command")
        if not own and any(_same(by, by_id, o.name, o.id) for o in cmd.owners):  # even one who has since handed it on
            raise CommandError(f"{by} has had this command handed to them, so someone else has to approve it")
        have = roles if roles is not None else self.roles_of(by)
        if cmd.approvers and not roles_at(have, site) & set(cmd.approvers):
            lost = self._by_site and site is None
            raise CommandError(f"approving needs one of the roles {cmd.approvers}" + (
                f" at {site}" if site else f", and Helm can't tell which site {cmd.target} is at" if lost else ""))

    @staticmethod
    def _not_yet(cmd: Command, by: str, by_id: str | None) -> None:
        if any(_same(by, by_id, a.by, a.by_id) for a in cmd.approvals):
            raise CommandError(f"{by} already approved this command")

    @staticmethod
    def _asks(policy: Policy, cmd: Command) -> bool:
        """Whether a policy asks for other approvals than the one a command was asked for under."""
        if cmd.restart:  # it has more than its policy's own number already
            return policy.approvals > cmd.approvals_needed or policy.approvers != cmd.approvers
        return ((policy.approvals, policy.approvers, cmd.target in policy.own_approval)
                != (cmd.approvals_needed, cmd.approvers, cmd.own_approval))

    async def approve(self, command_id: str, by: str, note: str = "", roles: list[str] | None = None,
                      by_id: str | None = None, checked: Sequence[str] = ()) -> Command:
        """Add one approval, which only a person can give. The requester can't approve their own command unless the policy
        lists its target under ``own_approval``. Nobody it was reassigned to can, and nobody can approve twice. For one that
        starts equipment again, ``checked`` has the checks that this person made, and it takes them all."""
        self._person(by, "approve")
        asked = self.get(command_id)
        held, site = await self.held(asked), await self._site(asked)
        with self.db.transaction():
            cmd = self._pending(command_id)
            self._may_approve(cmd, by, by_id, roles, site)
            if stops := held.reasons + self._held_since(cmd, held):
                raise CommandError(f"{'; '.join(stops)}. The hold has to be lifted first: one for work by whoever placed it, any "
                                   "other by someone who may approve")
            self._not_yet(cmd, by, by_id)
            if cmd.restart and (left := self._unchecked(cmd.restart, checked)):
                raise CommandError(f"this starts it again, so check first and say so: {'; '.join(left)}")
            made = [c.id for c in cmd.restart.checks] if cmd.restart else []
            cmd.site = cmd.site or site  # where it was when someone said yes to it
            cmd.approvals.append(Approval(by=by, by_id=by_id, at=now(), note=note, checked=made))
            self._save(cmd)
            said: dict[str, Any] = {"checked": made} if made else {}
            approved = self._event(cmd, "approved", by, **said, note=note, approvals=len(cmd.approvals),
                                   needed=cmd.approvals_needed)
        if len(cmd.approvals) >= cmd.approvals_needed:
            return await self._run(cmd, by, approved)
        return cmd

    async def reject(self, command_id: str, by: str, note: str, roles: list[str] | None = None,
                     by_id: str | None = None) -> Command:
        """Say no to a waiting command, for good. Only someone who could approve it may: a no takes the decision from whoever
        has it. Anyone else can put it on hold. ``note`` says why, for whoever asked for it."""
        self._person(by, "reject")
        if not (note := note.strip()):
            raise CommandError("say why: a rejection needs its reason in note")
        site = await self._site(self.get(command_id))
        with self.db.transaction():
            cmd = self._pending(command_id)
            try:
                self._may_approve(cmd, by, by_id, roles, site)
            except CommandError as e:
                owns = _same(by, by_id, cmd.owner, cmd.owner_id)
                other = "As its owner you can cancel it" if owns else "Anyone can put it on hold"
                raise CommandError(f"only someone who could approve this command can reject it: {e}. {other}") from e
            cmd.state, cmd.reasons = CommandState.REJECTED, [f"rejected by {by}: {note}"]
            self._save(cmd)
            self._event(cmd, "rejected", by, note=note)
        return cmd

    async def cancel(self, command_id: str, by: str, by_id: str | None = None) -> Command:
        if self._made_up(by, by_id):
            self._keep_apart(by, by_id, await self._site(self.get(command_id)), f"command {command_id}")
        with self.db.transaction():
            cmd = self._pending(command_id)
            if not _same(by, by_id, cmd.owner, cmd.owner_id):
                raise CommandError(f"only its owner, {cmd.owner}, can cancel a command")
            cmd.state = CommandState.CANCELLED
            self._save(cmd)
            self._event(cmd, "cancelled", by)
        return cmd

    async def reassign(self, command_id: str, to: str, by: str, *, owner: str | None = None, handover_id: str | None = None,
                       by_id: str | None = None) -> Command:
        """Give a waiting command to someone else, who follows it from now and may cancel it. Its owner can, or a service
        carrying out a handover the next person accepted. ``owner`` is whose the caller thinks it is.

        Who asked for it stays on it: they still can't approve it, and neither can anyone who has had it since."""
        to = to.strip()
        kind = ActorKind.of(by)
        if not by.strip() or kind is ActorKind.AGENT:
            raise CommandError(f"{by or 'nobody'} can't reassign a command: its owner can, or a service handing over their work")
        if not to or ActorKind.of(to) is not ActorKind.PERSON:
            raise CommandError("a command is reassigned to a person")
        site = await self._site(self.get(command_id))
        self._keep_apart(by, by_id, site, f"command {command_id}")
        self._keep_apart(to, None, site, f"command {command_id}")
        with self.db.transaction():
            cmd = self._pending(command_id)
            if handover_id and _one(cmd.owner, to) and cmd.owners:
                return cmd  # the same handover again: its answer was lost
            if kind is ActorKind.PERSON and not _same(by, by_id, cmd.owner, cmd.owner_id):
                raise CommandError(f"only its owner, {cmd.owner}, can reassign a command")
            if owner is not None and not _one(owner, cmd.owner):
                raise CommandError(f"command {command_id} is {cmd.owner}'s, not {owner}'s")
            if _one(to, cmd.owner):
                raise CommandError(f"command {command_id} is {to}'s already")
            if any(_one(a.by, to) for a in cmd.approvals):
                raise CommandError(f"{to} approved this command, so it can't be theirs too")
            before, cmd.owner, cmd.owner_id = cmd.owner, to, None  # a sign-in's id isn't known until they sign in here
            cmd.owners.append(Owner(name=to, at=now()))
            self._save(cmd)
            detail = {"from": before, "to": to} | ({"handover_id": handover_id} if handover_id else {})
            self._event(cmd, "reassigned", by, **detail)
        return cmd

    async def _judged(self, cmd: Command, held: Held) -> tuple[Policy | None, list[str], str | None]:
        """What a waiting command goes by now, every reason it couldn't run now, and where its target is."""
        site = await self._where(cmd.target)
        moved = cmd.site is not None and site != cmd.site and self._by_site
        cmd.site = cmd.site or site  # it had none to go by if no rule was for one site when it was asked for
        still = await self._still(cmd)  # first: nothing may wait between the count for the rate and the start of the command
        again = await self._restarting(first(self.policies.policies, cmd)[0], cmd)
        policy, reasons = await self._evaluate(cmd, now(), held)
        reasons += still
        if again and (cmd.restart is None or again.people > cmd.approvals_needed
                      or {(c.id, c.says) for c in again.checks} - {(c.id, c.says) for c in cmd.restart.checks}):
            reasons.append(f"starting it takes more than when this was asked for ({again.because}), so ask again")
        if policy and policy.name != cmd.policy and (policy.match.site or self._asks(policy, cmd)):
            # a yes under other rules isn't one under these, nor is one from another site's people
            reasons.append(f"it goes by policy {policy.name} now, not {cmd.policy}, so ask again")
        route = self._route(cmd)
        if route and route != cmd.adapter:  # nor is it one for whatever equipment that one reaches
            reasons.append(f"it goes to adapter {route} now, not {cmd.adapter}, so ask again")
        elif cmd.adapter and not route and not reasons:
            reasons.append(f"no adapter handles {cmd.action} on {cmd.target} now, so ask again")
        if moved:  # what was approved was for equipment there
            reasons.append(f"{cmd.target} was at {cmd.site} when this was asked for, and " + (
                f"is at {site} now" if site else "Helm can't tell where it is now") + ", so ask again")
        return policy, reasons, site

    async def standing(self, command_id: str, by: str = "", by_id: str | None = None,
                       roles: list[str] | None = None) -> dict[str, Any]:
        """How a waiting command stands, for whoever has to decide on it. ``checks`` has the policy it goes by, what that
        ``looks_at``, and what ``stops`` it now, holds apart: it is all checked again before the command runs. ``refuses`` says
        why ``by`` couldn't ``approve`` or ``reject`` it, whatever is on hold. Empty for one that no longer waits. Nothing
        changes, and nothing goes in the audit log."""
        cmd = self.get(command_id)
        if cmd.state is not CommandState.PENDING:
            return {}
        held, site = await self.held(cmd), await self._site(cmd)  # where it was asked for, as an approval goes by
        try:
            async with asyncio.timeout(CHECKED_IN):
                policy, reasons, _ = await self._judged(cmd, held)
            goes_by = policy.name if policy else None
            looks_at = self.policies.looks_at(policy, cmd) if policy else []
            if policy and cmd.call and self.catalog.covers(cmd.action):
                looks_at += [f"{n.signal} is {' or '.join(map(str, n.is_))}" for n in self.catalog.find(cmd.action).needs]
        except Exception as e:  # an interlock of someone else's: whoever wants to reject the command still gets to read it
            log.warning("can't say how command %s stands: %s", cmd.id, type(e).__name__)
            goes_by, looks_at, reasons = cmd.policy, [], [f"Helm couldn't check it now ({type(e).__name__})"]
        if cmd.expires and now() > cmd.expires:
            reasons.append("its approval window closed")
        out: dict[str, Any] = {"checks": {
            "policy": goes_by, "looks_at": looks_at,
            "stops": [r for r in reasons if r not in held.reasons]}}  # fmt: skip
        if by.strip():
            out["refuses"] = refuses = {}
            for verb in ("approve", "reject"):
                try:
                    self._person(by, verb)
                    self._may_approve(cmd, by, by_id, roles, site)
                    if verb == "approve":
                        self._not_yet(cmd, by, by_id)
                except CommandError as e:
                    refuses[verb] = str(e)
        return out

    async def _run(self, cmd: Command, actor: str, cause: str) -> Command:
        """Check again (time has passed since the request), then hand the command to its adapter. ``cause`` is the
        event that let it run (its request, or the last approval); the outcome names the ``started`` event.

        The checks wait on others, and meanwhile the command can be approved once more, rejected, cancelled or expired.
        So whoever moves it out of ``pending`` first decides, and it reaches its adapter at most once."""
        before = await self._look(cmd)
        held = await self.held(cmd)
        policy, reasons, site = await self._judged(cmd, held)
        with self.db.transaction():
            locked = self._lock(cmd.id)
            cmd = self.get(cmd.id)  # with any approval that came in meanwhile
            cmd.site = cmd.site or site
            if not locked:
                return cmd
            reasons += self._held_since(cmd, held)
            if cmd.expires and now() > cmd.expires:
                reasons.append("its approval window closed")
            cmd.state, cmd.reasons = CommandState.BLOCKED if reasons else CommandState.RUNNING, reasons
            self._save(cmd)
            if reasons:
                self._event(cmd, "blocked", "helm", causation=cause, reasons=reasons)
                return cmd
            started = self._event(cmd, "started", actor, causation=cause, adapter=cmd.adapter, acts_on=cmd.acts_on,
                                  **({"call": cmd.call} if cmd.call else {}))
            self.db.execute("INSERT INTO helm_running (command_id, started, runner, beat) VALUES (?, ?, ?, 0)",
                            (cmd.id, started, self._me))
        assert cmd.adapter is not None
        since = now()
        try:
            async with self._beating(cmd.id):
                result = await self.adapters[cmd.adapter].execute(cmd.called())
        except Exception as e:  # any adapter failure is recorded; Helm never retries a command on its own
            with self.db.transaction():
                self.db.execute("DELETE FROM helm_running WHERE command_id = ?", (cmd.id,))
                cmd.state, cmd.reasons = CommandState.FAILED, [f"{type(e).__name__}: {e}"]
                self._save(cmd)
                self._event(cmd, "failed", "helm", causation=started, error=cmd.reasons[0])
            return cmd
        with self.db.transaction():
            self.db.execute("DELETE FROM helm_running WHERE command_id = ?", (cmd.id,))
            cmd.state, cmd.result = CommandState.SUCCEEDED, result
            if cmd.expected and before is not None and policy and policy.confirm:
                value = before[1]
                cmd.confirmation = Confirmation(expected=cmd.expected, until=now() + parse_duration(policy.confirm.within),
                                                since=since, before=when(value, cmd.expected) if value else None,
                                                was=value["value"] if value and value.get("quality") == "good" else None,
                                                already=value is not None and right(value, cmd.expected),
                                                clock_s=clock_s(result))
            self._save(cmd)
            succeeded = self._event(cmd, "succeeded", "helm", causation=started, result=result)
            if cmd.confirmation:
                self.db.execute("INSERT INTO helm_unconfirmed (command_id, succeeded) VALUES (?, ?)", (cmd.id, succeeded))
        return cmd

    @contextlib.asynccontextmanager
    async def _beating(self, command_id: str) -> AsyncIterator[None]:
        """Show that this Helm is still at a command, so that another on the same database leaves it alone."""
        async def beat() -> None:
            while True:
                await asyncio.sleep(BEAT)
                with contextlib.suppress(Exception):
                    self.db.execute("UPDATE helm_running SET beat = beat + 1 WHERE command_id = ?", (command_id,))

        task = asyncio.create_task(beat(), name=f"helm-beat-{command_id}")
        try:
            yield
        except asyncio.CancelledError:  # it was cut off here, so nobody will write down how it ended
            self.db.execute("UPDATE helm_running SET runner = '' WHERE command_id = ?", (command_id,))
            raise
        finally:
            task.cancel()

    def settle_lost(self, at: float | None = None) -> list[str]:
        """Fail each running command whose Helm stopped before it wrote down how it ended. Nobody knows whether the equipment
        acted, and the command says so. Helm doesn't run it again.

        One that another Helm is still carrying out is left alone. Whether it is shows in its signs, and they are timed by this
        Helm's own clock, so the clocks of two don't have to agree. If a Helm that was only held up finishes after all, what it
        writes down then is how the command ended."""
        at = time.monotonic() if at is None else at
        # one that was running before Helm kept signs has none yet
        for r in self.db.query("SELECT id FROM helm_commands WHERE state = 'running' "
                               "AND id NOT IN (SELECT command_id FROM helm_running)"):
            self.db.execute("INSERT INTO helm_running (command_id, runner, beat) VALUES (?, '', 0) ON CONFLICT DO NOTHING",
                            (r["id"],))
        rows = self.db.query("SELECT * FROM helm_running WHERE runner <> ?", (self._me,))
        before, self._beats = self._beats, {}
        for r in rows:
            was = before.get(r["command_id"])
            self._beats[r["command_id"]] = was if was and was[0] == r["beat"] else (r["beat"], at)
        out: list[str] = []
        for r in rows:
            if at - self._beats[r["command_id"]][1] < LOST:
                continue
            with self.db.transaction():
                if not self.db.execute("DELETE FROM helm_running WHERE command_id = ? AND beat = ?",
                                       (r["command_id"], r["beat"])):
                    continue  # it gave a sign, or another Helm has just settled it
                cmd = self.get(r["command_id"])
                if cmd.state is not CommandState.RUNNING:
                    continue
                cmd.state, cmd.reasons = CommandState.FAILED, [UNKNOWN]
                self._save(cmd)
                self._event(cmd, "failed", "helm", causation=r["started"], error=UNKNOWN)
                out.append(cmd.id)
        return out

    # -- whether it took effect ------------------------------------------------------------------------------
    @staticmethod
    def _expected(policy: Policy | None, params: dict[str, Any], would: dict[str, Any] | None) -> Expected | None:
        """What should be seen once a command took effect: the policy's word for it, or else its adapter's."""
        if policy is None or not policy.confirm:
            return None
        how = policy.confirm
        if how.component:
            if how.param and how.param not in params:  # an offer that nobody gave a value yet
                return None
            return Expected(component=how.component, value=params[how.param] if how.param else how.value, tolerance=how.tolerance)
        given = (would or {}).get("expected")
        return Expected.model_validate(given).model_copy(update={"tolerance": how.tolerance}) if given else None

    async def _look(self, cmd: Command) -> tuple[bool, dict[str, Any] | None, bool] | None:
        """Whether Relay answered, the last value that shows what a command does, and whether what it acts on gave that value
        its time. None when there is nothing to look
        for, or no Relay to ask."""
        if cmd.expected is None:
            return None
        try:
            states = await asyncio.wait_for(self.bus.state(cmd.expected.entity or cmd.target), LOOK)
            value = seen(states or [], cmd.expected)
            return None if states is None else (True, value, same_clock(states, value, cmd.acts_on))
        except Exception as e:  # nor may an answer that makes no sense stop the look at other commands
            log.warning("no last value of %s: Relay did not answer (%s)", cmd.target, type(e).__name__)
            return False, None, False

    async def confirm(self, at: datetime | None = None) -> list[str]:
        """Look once whether each command that just ran took effect. Returns those that are settled, either way. What
        was being watched when Helm stopped is picked up again."""
        waiting = [(self.get(r["command_id"]), r["succeeded"])
                   for r in self.db.query("SELECT command_id, succeeded FROM helm_unconfirmed")]
        looks = await asyncio.gather(*(self._look(c) for c, _ in waiting))
        out: list[str] = []
        for (cmd, succeeded), look in zip(waiting, looks, strict=True):
            assert cmd.confirmation is not None
            heard, value, theirs = look or (False, None, False)
            looked = at or now()
            unheard, ahead_s = None if heard else self._unheard.setdefault(cmd.id, looked), cmd.confirmation.ahead_s
            cmd.confirmation = judge(cmd.confirmation, value, heard, looked, unheard, theirs)
            if heard or cmd.confirmation.state is not ConfirmState.WAITING:
                self._unheard.pop(cmd.id, None)
            if cmd.confirmation.state is ConfirmState.WAITING:
                if cmd.confirmation.ahead_s != ahead_s:  # kept, since later that value looks like one from after the command
                    with self.db.transaction():
                        # takes the row's lock, so another Helm that is settling it goes first
                        if self.db.execute("UPDATE helm_unconfirmed SET succeeded = succeeded WHERE command_id = ?", (cmd.id,)):
                            self._save(cmd)
                continue
            with self.db.transaction():
                if not self.db.execute("DELETE FROM helm_unconfirmed WHERE command_id = ?", (cmd.id,)):
                    continue  # another Helm on this database settled it
                self._save(cmd)
                c = cmd.confirmation
                self._event(cmd, c.state.value, "helm", causation=succeeded, expected=c.expected.model_dump(exclude_none=True),
                            saw=c.saw, **({"why": c.why} if c.why else {}))
            out.append(cmd.id)
        return out

    # -- holds -----------------------------------------------------------------------------------------------
    async def held(self, cmd: Command) -> Held:
        """What holds a command now. When the target's site isn't known, a hold on any site is taken to be on it. So is any
        hold for work when it isn't known what the target is part of, and one on any thing when it isn't known what is merged."""
        every = self.holds.active()
        out = Held(seen={h.id for h in every})
        active = [h for h in every if h.only_at in (None, cmd.site)]  # one in an exercise is on nothing real
        if everything := [h for h in active if h.site == EVERYWHERE]:  # wherever it is, so nobody needs to be asked
            out.holds = everything
            out.reasons = [cause(h) for h in everything]
            return out
        unreal = cmd.site in self.exercises()
        if unreal:  # and what is real says nothing of an exercise, also when Lattice can't tell them apart
            active = [h for h in active if h.only_at or h.site in (None, EVERYWHERE, cmd.site)]
        out.holds = [h for h in active if on(h, cmd)]
        out.reasons = [cause(h) for h in out.holds]
        if sites := [h for h in active if h.site]:
            at = await self._site_of(cmd.target, {str(h.site) for h in sites})
            here = [h for h in sites if at is None or h.site == at]
            out.holds += here
            out.reasons += [cause(h) + ("" if at else f" (and Helm can't tell which site {cmd.target} is at)") for h in here]
        if work := [h for h in active if h.for_work and not on(h, cmd)]:
            things = [str(h.target) for h in work]
            parts = await self._parts(cmd.target, things)
            rule = first(self.policies.policies, cmd)[0]
            starts: list[str | None] = [""] * len(work)
            if rule and rule.restart:  # nor is what feeds it started while somebody works on it
                starts = await self._started_by(cmd.target, things, rule.restart.fed_by)
            for h, part, start in zip(work, parts, starts, strict=True):
                if part is False and start != "" and not (start is None and unreal and h.only_at is None):
                    out.holds.append(h)
                    out.reasons.append(cause(h) + (f" ({start})" if start else
                                                   f" (and Helm can't tell whether {cmd.target} feeds it)"))
                elif part or (part is None and not (unreal and h.only_at is None)):
                    out.holds.append(h)
                    out.reasons.append(cause(h) + (f" ({cmd.target} is part of it)" if part else
                                                   f" (and Helm can't tell whether {cmd.target} is part of it)"))
        if others := [h for h in active if h.target and not h.for_work and not on(h, cmd)]:
            for h, same in zip(others, await self._merged(cmd.target, [str(h.target) for h in others]), strict=True):
                if same or (same is None and not (unreal and h.only_at is None)):
                    out.holds.append(h)
                    out.reasons.append(cause(h) + (f" ({cmd.target} is the same thing now)" if same else
                                                   f" (and Helm can't tell whether {cmd.target} is the same thing)"))
        return out

    async def _names(self, target: str) -> tuple[set[str], bool]:
        """The id a hold was called on, the one it has in Lattice now and those a policy still names it by, and whether
        that could be told."""
        if self.finder is None:
            return {target}, True
        named = sorted({p.match.target for p in self.in_force() if not set("*?[") & set(p.match.target)})
        try:
            is_now = await self.finder.current(target)
        except NotKnown:
            is_now = target
        except Exception as e:
            log.warning("can't tell what %s is now (%s), so lifting its hold takes any approver's role", target, type(e).__name__)
            return {target}, False
        same = await self._merged(target, named)
        return {target, is_now, *(n for n, s in zip(named, same, strict=True) if s)}, None not in same

    async def _merged(self, target: str, held: list[str]) -> list[bool | None]:
        """Whether a target and each held entity are one thing since a merge, asked of Lattice each time; None when that can't
        be told. Without a Lattice nothing is merged, and an id it doesn't know is only itself."""
        if self.finder is None:
            return [False] * len(held)
        finder = self.finder

        async def now_is(entity: str) -> str | None:
            try:
                return await finder.current(entity)
            except NotKnown:
                return entity
            except Exception as e:
                log.warning("can't tell what %s is now (%s), so a hold on any thing is on it", entity, type(e).__name__)
                return None

        is_now, *others = await asyncio.gather(*(now_is(e) for e in (target, *held)))
        return [None if is_now is None or other is None else is_now == other for other in others]

    async def _parts(self, target: str, held: list[str]) -> list[bool | None]:
        """Whether a target is part of each held entity, asked of Lattice each time; None when that can't be told."""
        if self.finder is None:
            return [None] * len(held)
        try:
            above = await self.finder.above(target)
        except Exception as e:
            log.warning("can't tell what %s is part of (%s), so every hold for work is on it", target, type(e).__name__)
            return [None] * len(held)

        async def part(of: str) -> bool | None:
            if of in above:
                return True
            try:  # it can have been merged into another since
                return await self.finder.current(of) in above if self.finder else None
            except Exception as e:
                log.warning("can't tell what %s is now (%s), so the hold for work on it is on everything", of, type(e).__name__)
                return None

        return list(await asyncio.gather(*(part(of) for of in held)))

    async def _site_of(self, target: str, held: set[str]) -> str | None:
        if self.finder is None:
            return None
        try:
            return await self.finder.site_of(target, sorted(held | await self._sites()))
        except Exception as e:
            log.warning("can't tell which site %s is at (%s), so whatever goes by its site refuses", target,
                        e if isinstance(e, NotKnown) else type(e).__name__)
            return None

    async def _lost(self, target: str) -> str:
        """Why nobody can tell where a target is, in Lattice's words when it gave a reason."""
        try:
            if self.finder is not None:
                await self.finder.site_of(target, sorted(await self._sites()))
        except NotKnown as e:
            return f" ({e})"
        except Exception as e:
            return f" (Lattice did not answer: {type(e).__name__})"
        return ""

    async def _sites(self) -> set[str]:
        """Every site this Helm knows of. Relay not answering leaves its own, those set up here and those its policies name."""
        self._catch_up()
        out = {self.cfg.site, *(r["site"] for r in self.setups.rows())}
        out |= self._named()
        out |= {str(i["site"]) for p in self.policies.policies for i in p.interlocks if i.get("site")}
        with contextlib.suppress(Exception):
            out |= {str(s["site"]) for s in await self.bus.sites()}
        return out

    def _held_since(self, cmd: Command, held: Held) -> list[str]:
        """Holds called while a command was being checked. There is no time left to ask where the target is, so a new
        hold on any site or for any work counts, and so does one on any thing that Lattice may have merged with it. Call it
        inside the transaction that decides."""
        return [cause(h) for h in self.holds.active()
                if h.id not in held.seen and h.only_at in (None, cmd.site)
                and (h.site or h.for_work or (h.target and self.finder) or on(h, cmd))]

    async def shown(self, commands: list[Command]) -> list[dict[str, Any]]:
        """Commands as a caller sees them: each with the ``holds`` on it while it waits, and whether it is an ``exercise``."""
        waiting = [c for c in commands if c.state is CommandState.PENDING]
        held = dict(zip((c.id for c in waiting), await asyncio.gather(*(self.held(c) for c in waiting)), strict=True))
        unreal = self.exercises()
        return [c.model_dump(mode="json") | {"exercise": c.site in unreal}
                | {"holds": [self._hold_out(h, c.site) for h in (held[c.id].holds if c.id in held else [])]} for c in commands]

    def _hold_out(self, h: Hold, site: str | None) -> dict[str, Any]:
        """A hold, and whether it takes two people to lift it for whoever placed it."""
        if h.override_asked and now() - h.override_asked.at > OVERRIDE_WAITS:
            h = h.model_copy(update={"override_asked": None})
        return h.model_dump(mode="json") | ({"two_to_override": True} if self._two_to_override(h, site) else {})

    def _two_to_override(self, h: Hold, site: str | None) -> bool:
        """Whether lifting somebody else's hold for work takes two people: where a policy says what a restart takes. When nobody
        can tell where it is, a hold of an exercise is at its site, and any other is at a real one."""
        if not h.for_work:
            return False
        at, unreal = site or h.only_at, self.exercises()
        return any(p.restart and (p.match.about(at) if at else p.match.site not in unreal) for p in self.in_force())

    async def shown_holds(self, holds: list[Hold]) -> list[dict[str, Any]]:
        """Holds as a caller sees them: each says whether what it is on is an ``exercise``'s."""
        self._catch_up()
        unreal = self.exercises()

        async def site(h: Hold) -> str | None:
            if h.command_id:
                return self.get(h.command_id).site
            return h.site or (await self._where(h.target) if h.target else None)

        matters = unreal or any(p.restart for p in self.in_force())
        sites = await asyncio.gather(*(site(h) for h in holds)) if matters else [None] * len(holds)
        return [self._hold_out(h, at) | {"exercise": at in unreal} for h, at in zip(holds, sites, strict=True)]

    def exercises(self) -> set[str]:
        """The sites that aren't real."""
        return {r["site"] for r in self.setups.rows() if r["body"].get("exercise")}  # one that no longer fits says so too

    def _made_up(self, person: str, person_id: str | None = None) -> str | None:
        """The site of an exercise that somebody is made up for: only setups of exercises name them, or their token is
        for exercises. None for a person who signed in, whom the provider knows, and for whoever nothing here names."""
        if person_id is None and (only := self._only_at(person)) is not None:
            return " and ".join(only)
        if person_id is not None or ActorKind.of(person) is not ActorKind.PERSON or person in self.file.roles:
            return None
        named = [r for r in self.setups.rows() if person in (r["body"].get("roles") or {})]
        return str(named[0]["site"]) if named and all(r["body"].get("exercise") for r in named) else None

    def _only_at(self, name: str) -> list[str] | None:
        """The only sites a caller with its own token may act at, when it is for exercises."""
        return next((c.exercises for c in self.file.http.callers if c.name == name), None)

    def _apart(self, by: str, by_id: str | None, site: str | None, what: str) -> str | None:
        """Why somebody can't act on ``what`` at a site: they are made up, and it is real or may be (areed145/relay#493)."""
        if (at := self._made_up(by, by_id)) is None:
            return None
        if site in self.exercises():
            if by_id is not None or (only := self._only_at(by)) is None or site in only:
                return None
            return f"{by} is for the exercise at {at}, and {what} is at {site}"
        where = f"{site}, which is real" if site else "a site that Helm can't tell is part of an exercise"
        return f"{by} is made up for the exercise at {at}, and {what} is at {where}"

    def _keep_apart(self, by: str, by_id: str | None, site: str | None, what: str) -> None:
        if why := self._apart(by, by_id, site, what):
            raise CommandError(why)

    async def hold(self, by: str, *, command_id: str | None = None, target: str | None = None, site: str | None = None,
                   for_work: bool = False, reason: str = "", by_id: str | None = None) -> Hold:
        """Stop one waiting command, every command to one entity, or every command at one site. Any person may. Each
        person's hold is their own, so one lifted leaves the others; asking for the same one twice answers with the first.
        ``for_work`` is for someone who works on the entity: it covers what is part of it, and only they lift it."""
        self._person(by, "hold")
        command_id, target, site = ((v or "").strip() or None for v in (command_id, target, site))
        if sum(bool(v) for v in (command_id, target, site)) != 1:
            raise CommandError("a hold is on one thing: a command_id, a target or a site")
        if site and site not in (known := await self._sites()):  # a misspelled one would stop nothing
            raise CommandError(f"no site {site!r} here (have: {', '.join(sorted(known))})")
        if for_work:
            if not target:
                raise CommandError("a hold for work is on the equipment worked on: give a target")
            await self._known(target)
        only_at = None
        if self._made_up(by, by_id) or self.exercises():
            at = site
            try:
                async with asyncio.timeout(HOLD_WAIT):  # stopping something never waits for a slow Lattice
                    at = at or await (self._site(self.get(command_id)) if command_id else self._where(str(target)))
            except TimeoutError:
                log.warning("Lattice is slow to say where %s is, so the hold on it goes by its name", target or command_id)
            self._keep_apart(by, by_id, at, command_id or target or "everything")
            only_at = at if at in self.exercises() else None
        with self.db.transaction():
            cmd = self._pending(command_id) if command_id else None
            scope = (command_id, target, site)
            for h in self.holds.active():
                if (h.command_id, h.target, h.site, h.for_work, h.by) == (*scope, for_work, by):
                    return h
            hold = new_hold(by, by_id, reason.strip(), *scope, for_work)
            hold.only_at = only_at
            self.holds.add(hold)
            self._hold_event(hold, "placed", by, hold.reason, cmd)
        return hold

    def hold_all(self, by: str, reason: str) -> Hold:
        """A hold on everything, for before Helm is served: put back from a backup, it doesn't know what ran since
        (relay#744). It covers sites that are set up or heard of later too, and is lifted like one on a site."""
        self._person(by, "hold")
        with self.db.transaction():
            for h in self.holds.active():
                if h.site == EVERYWHERE and h.by == by:
                    return h
            hold = new_hold(by, None, reason.strip(), None, None, EVERYWHERE, False)
            self.holds.add(hold)
            self._hold_event(hold, "placed", by, hold.reason, None)
        return hold

    async def _known(self, target: str) -> None:
        """Refuse an entity Lattice doesn't have: a misspelled one would leave the equipment running. When Lattice doesn't
        answer the hold is placed, since stopping has to work then too."""
        if self.finder is None:
            return
        try:
            await self.finder.current(target)
        except NotKnown as e:
            raise CommandError(f"{e}, so a hold for work on it would not cover the equipment") from e
        except Exception as e:
            log.warning("placing a hold for work on %s without asking Lattice about it (%s)", target, type(e).__name__)

    async def lift(self, hold_id: str, by: str, reason: str, *, override: bool = False, roles: list[str] | None = None,
                   by_id: str | None = None) -> Hold:
        """End a hold, with a reason. For one command it takes someone who could approve that command; for an entity or a
        site, someone with an approver role in a policy that covers it. Nothing runs because of it: a command that waited
        still needs its approvals.

        A hold for work is lifted by the person who placed it, whatever their roles. Someone else with the role can only with
        ``override``, and ``control.hold.overridden`` says so to whoever is to be told. Where a policy says what a ``restart``
        takes, that takes two people: the first is kept on the hold, which stays on, and another one's ``override`` within a
        day lifts it."""
        self._person(by, "lift a hold on")
        if not (reason := reason.strip()):
            raise CommandError("say why: lifting a hold needs its reason")
        seen = self.holds.get(hold_id)
        site = None if seen.site == EVERYWHERE else seen.site or await (
            self._site(self.get(seen.command_id)) if seen.command_id else self._where(str(seen.target)))
        self._keep_apart(by, by_id, site, seen.command_id or seen.target or "everything")
        names, sure = await self._names(seen.target) if seen.target else (set(), True)
        with self.db.transaction():
            hold = self.holds.get(hold_id)
            cmd = None
            if hold.lifted_at is None and hold.command_id:
                cmd = self._pending(hold.command_id)
                try:
                    self._may_approve(cmd, by, by_id, roles, site)
                except CommandError as e:
                    raise CommandError(f"only someone who could approve this command can lift its hold: {e}") from e
                if (_same(by, by_id, cmd.requested_by, cmd.requested_by_id)  # their own approval doesn't overrule someone else
                        and not _same(by, by_id, hold.by, hold.by_id)):
                    raise CommandError(f"{hold.by} put your command on hold, so someone else has to lift it")
            elif hold.lifted_at is None and not (hold.for_work and _same(by, by_id, hold.by, hold.by_id)):
                if hold.for_work and not override:
                    raise CommandError(f"{hold.by} is working on {hold.target}, so it is theirs to lift. If they can't, make "
                                       "sure that nobody is at the equipment, and then override it")
                hold.overridden = hold.for_work
                here = [p for p in self.in_force() if site is None or p.match.about(site)]
                need = sorted({r for p in here for r in p.approvers
                               if hold.site or not sure or any(fnmatchcase(n, p.match.target) for n in names)})
                if hold.for_work and not need:  # its parts can have policies that the equipment itself has not
                    need = sorted({r for p in here for r in p.approvers})
                held = roles if roles is not None else self.roles_of(by)
                have = roles_at(held, site)
                everything = hold.site == EVERYWHERE
                if everything and _same(by, by_id, hold.by, hold.by_id):  # theirs, and they may approve somewhere
                    have |= {r.partition("@")[0] for r in held}
                if need and not have & set(need):
                    where = " at every site, or to have placed it and have one somewhere" if everything else ""
                    raise CommandError(f"lifting this hold needs one of the roles {need}{where}")
                if hold.for_work and self._two_to_override(hold, site):
                    was = hold.override_asked
                    fresh = was is not None and now() - was.at <= OVERRIDE_WAITS
                    if was is None or not fresh or _same(by, by_id, was.by, was.by_id):
                        hold.overridden = False
                        if fresh:
                            return hold  # asking twice is still one person
                        hold.override_asked = Asking(by=by, by_id=by_id, reason=reason, at=now())
                        if not self.holds.keep(hold):
                            raise CommandError(f"{self.holds.get(hold_id).lifted_by} lifted this hold already")
                        self._hold_event(hold, "override_asked", by, reason, None)
                        return hold
            hold.lifted_by, hold.lifted_by_id, hold.lifted_at, hold.lift_reason = by, by_id, now(), reason
            if not self.holds.lift(hold):
                raise CommandError(f"{self.holds.get(hold_id).lifted_by} lifted this hold already")
            self._hold_event(hold, "overridden" if hold.overridden else "lifted", by, reason, cmd)
        return hold

    def _hold_event(self, hold: Hold, event: str, by: str, reason: str, cmd: Command | None) -> None:
        """A hold on a command is part of that command's audit trail and chain; any other has its own."""
        ref = cmd.id if cmd else hold.id
        scope = {k: v for k in ("command_id", "target", "site") if (v := getattr(hold, k))}
        if hold.for_work:
            scope |= {"for_work": True} | ({"placed_by": hold.by} if hold.overridden or event == "override_asked" else {})
            if hold.overridden and hold.override_asked:
                scope |= {"asked_by": hold.override_asked.by}
        self.audit.append(ref, by, f"hold_{event}", {"hold_id": hold.id, **scope, "note": reason})
        target = cmd.target if cmd else hold.target
        self.outbox.record(f"hold.{event}", ref, {"hold_id": hold.id, **scope, "by": by, "reason": reason},
                           entities=[target] if target else [], correlation=cmd.correlation if cmd else None, actor=by)

    def expire(self, at: datetime | None = None) -> list[str]:
        """Expire every pending command past its approval window."""
        at = at or now()
        out: list[str] = []
        late = self.db.query("SELECT id, expires FROM helm_commands WHERE state = 'pending' AND expires < ?", (iso(at),))
        for r in late:
            with self.db.transaction():  # one each: holding one while waiting for the next can lock out another Helm for good
                if not self._lock(r["id"]):
                    continue
                cmd = self.get(r["id"])
                cmd.state = CommandState.EXPIRED
                self._save(cmd)
                self._event(cmd, "expired", "helm", expired_at=iso(parse_time(r["expires"])))
                out.append(cmd.id)
        return out
