"""``HelmService``: request, preview, approve, reject, cancel and run commands, shared by the API, MCP and CLI.

A command's path: route it to an adapter, find the first policy that matches, check its limits and interlocks, then
wait for approvals (if the policy needs any), check again, and run. Every step goes to the hash-chained audit log
and, through the outbox, to Relay as ``control.<site>.command.*``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime, timedelta
from typing import Any

from relay import new_id

from .adapters import Adapter, AdapterError, build_adapter
from .audit import AuditLog
from .bus import Bus, Outbox
from .config import Config
from .db import Database, dumps, iso, loads, now, parse_time
from .models import ActorKind, Approval, Command, CommandState, Owner
from .policy import Policies, Policy
from .reach import LatticeSites, SiteFinder
from .settings import parse_duration

log = logging.getLogger("helm.service")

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
CREATE INDEX IF NOT EXISTS helm_commands_state ON helm_commands (state, created)
"""


class CommandError(ValueError):
    """A request that can't be done as asked: approving your own command, approving twice, a finished command."""


def _same(name: str, name_id: str | None, other: str, other_id: str | None) -> bool:
    """Whether two actors are one person: the same name, or the same sign-in under a name since changed."""
    return name == other or (name_id is not None and name_id == other_id)


class HelmService:
    def __init__(self, cfg: Config, db: Database, bus: Bus, adapters: dict[str, Adapter] | None = None,
                 finder: SiteFinder | None = None) -> None:
        self.cfg = cfg
        self.db = db
        self.bus = bus
        db.script(DDL)
        self.audit = AuditLog(db)
        self.outbox = Outbox(db, bus, domain="control")
        self.policies = Policies(cfg.policies, bus, finder or (LatticeSites(cfg.lattice) if cfg.lattice else None))
        self.adapters: dict[str, Adapter] = adapters if adapters is not None else {
            name: build_adapter(name, raw) for name, raw in cfg.adapters.items()}
        for r in cfg.routes:
            if r.adapter not in self.adapters:
                raise ValueError(f"route to unknown adapter {r.adapter!r}")
        self._tasks: list[asyncio.Task[None]] = []

    # -- lifecycle -------------------------------------------------------------------------------------------
    async def start(self) -> None:
        self._tasks.append(asyncio.create_task(self.connect(), name="helm-connect"))
        self._tasks.append(asyncio.create_task(self._sweeper(), name="helm-expiry"))

    async def connect(self) -> None:
        await self.bus.start()
        self.outbox.start()

    async def _sweeper(self) -> None:
        every = parse_duration(self.cfg.sweep).total_seconds()
        while True:
            await asyncio.sleep(every)
            with contextlib.suppress(Exception):
                self.expire()

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        await self.outbox.stop()
        await self.bus.close()

    def info(self) -> dict[str, Any]:
        return {"site": self.cfg.site, "relay": self.cfg.relay.enabled, "connected": self.bus.connected,
                "unsent_events": self.outbox.unsent(), "policies": [p.name for p in self.policies.policies],
                "adapters": sorted(self.adapters), "audit": self.audit.verify()}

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
                 owner: str | None = None) -> list[Command]:
        sql, args = "SELECT body FROM helm_commands WHERE 1=1", []
        if state:
            sql += " AND state = ?"
            args.append(state.value)
        if target:
            sql += " AND target = ?"
            args.append(target)
        if owner is not None:  # in the body only, so the limit is counted here
            rows = self.db.query(sql + " ORDER BY created DESC", args)
            return [c for r in rows if (c := Command.model_validate(loads(r["body"]))).owner == owner][:limit]
        rows = self.db.query(sql + " ORDER BY created DESC LIMIT ?", [*args, limit])
        return [Command.model_validate(loads(r["body"])) for r in rows]

    def roles_of(self, person: str) -> list[str]:
        return self.cfg.roles.get(person, [])

    # -- the path of a command -------------------------------------------------------------------------------
    def _route(self, cmd: Command) -> str | None:
        return next((r.adapter for r in self.cfg.routes if r.match.fits(cmd)), None)

    async def _evaluate(self, cmd: Command, at: datetime) -> tuple[Policy | None, list[str]]:
        reasons: list[str] = []
        if cmd.adapter is None:
            reasons.append(f"no adapter handles {cmd.action} on {cmd.target}")
        policy = self.policies.find(cmd)
        if policy is None:
            reasons.append("no policy allows this command")
            return None, reasons
        reasons += await self.policies.checks(policy, cmd, at)
        if policy.max_per_hour is not None:
            since = iso(at - timedelta(hours=1))
            row = self.db.one("SELECT COUNT(*) AS n FROM helm_commands WHERE target = ? AND action = ? "
                              "AND state IN ('running', 'succeeded', 'failed') AND created >= ?",
                              (cmd.target, cmd.action, since))
            if row and int(row["n"]) >= policy.max_per_hour:
                reasons.append(f"more than {policy.max_per_hour} per hour on {cmd.target}")
        return policy, reasons

    def _event(self, cmd: Command, event: str, actor: str, eid: str | None = None, causation: str | None = None,
               **detail: Any) -> str:
        self.audit.append(cmd.id, actor, event, detail)
        return self.outbox.record(f"command.{event}", cmd.id,
                           {"command_id": cmd.id, "target": cmd.target, "action": cmd.action, "state": cmd.state.value,
                            **detail}, entities=[cmd.target], correlation=cmd.correlation, actor=actor, eid=eid,
                                  causation=causation)

    def _new(self, target: str, action: str, params: dict[str, Any] | None, requested_by: str, reason: str,
             case_id: str | None, correlation: str | None, requested_by_id: str | None = None) -> Command:
        t = now()
        cmd = Command(id=f"cmd_{new_id()}", target=target, action=action, params=dict(params or {}),
                      requested_by=requested_by, requested_by_id=requested_by_id, reason=reason, case_id=case_id,
                      correlation=correlation, created=t, updated=t)
        cmd.adapter = self._route(cmd)
        return cmd

    async def preview(self, target: str, action: str, params: dict[str, Any] | None = None, *,
                      requested_by: str = "api") -> dict[str, Any]:
        """A dry run: what policy applies, what would stop it, and what the adapter would send. Nothing changes."""
        cmd = self._new(target, action, params, requested_by, "", None, None)
        policy, reasons = await self._evaluate(cmd, now())
        would: dict[str, Any] | None = None
        if cmd.adapter:
            try:
                would = await self.adapters[cmd.adapter].dry_run(cmd)
            except AdapterError as e:
                reasons.append(str(e))
        self.audit.append(cmd.id, requested_by, "previewed", {"target": target, "action": action,
                                                              "params": cmd.params, "reasons": reasons})
        return {"allowed": not reasons, "reasons": reasons, "policy": policy.name if policy else None,
                "approvals_needed": policy.approvals if policy else None, "adapter": cmd.adapter, "would": would}

    async def request(self, target: str, action: str, params: dict[str, Any] | None = None, *, requested_by: str,
                      reason: str = "", case_id: str | None = None, correlation: str | None = None,
                      causation: str | None = None, requested_by_id: str | None = None) -> Command:
        """Ask for a command. It runs at once if its policy needs no approvals, else waits as ``pending``.

        ``causation`` is the id of the message that directly caused the request (say, the Dispatch event a step
        acted on); a person's own request has none."""
        cmd = self._new(target, action, params, requested_by, reason, case_id, correlation, requested_by_id)
        at = cmd.created
        policy, reasons = await self._evaluate(cmd, at)
        if cmd.adapter:
            try:
                await self.adapters[cmd.adapter].dry_run(cmd)
            except AdapterError as e:
                reasons.append(str(e))
        if policy:
            cmd.policy, cmd.approvals_needed, cmd.approvers = policy.name, policy.approvals, list(policy.approvers)
            cmd.expires = at + parse_duration(policy.expires)
        # The correlation rule: a request caused by a case carries the case's correlation; one that nothing caused
        # starts a chain from its own requested event, so approved, running and done all carry it.
        first = str(new_id())
        if cmd.correlation is None:
            cmd.correlation = first
        with self.db.transaction():
            cmd.state = CommandState.BLOCKED if reasons else CommandState.PENDING
            cmd.reasons = reasons
            self._save(cmd, new=True)
            self._event(cmd, "requested", requested_by, eid=first, causation=causation, params=cmd.params, reason=reason,
                        policy=cmd.policy)
            if reasons:
                self._event(cmd, "blocked", "helm", reasons=reasons)
        if not reasons and cmd.approvals_needed == 0:
            return await self._run(cmd, "helm", first)
        return self.get(cmd.id)

    def _hold(self, command_id: str) -> bool:
        """Lock a command that is still pending until the transaction ends, so that another Helm on the same database
        can't decide it meanwhile. False if it isn't pending."""
        return bool(self.db.execute("UPDATE helm_commands SET state = state WHERE id = ? AND state = 'pending'",
                                    (command_id,)))

    def _pending(self, command_id: str) -> Command:
        """A command to decide on, held. Call it inside the transaction that saves the decision."""
        held = self._hold(command_id)
        cmd = self.get(command_id)
        if not held:
            raise CommandError(f"command {command_id} is {cmd.state.value}")
        return cmd

    @staticmethod
    def _person(by: str, verb: str) -> None:
        """Agents and services may preview and request, never decide, whatever the policy says."""
        if not by.strip():
            raise CommandError(f"a person's name is needed to {verb} a command")
        if (kind := ActorKind.of(by)) is not ActorKind.PERSON:
            raise CommandError(f"{by} is {'an agent' if kind is ActorKind.AGENT else 'a service'}, "
                               f"and only a person can {verb} a command")

    async def approve(self, command_id: str, by: str, note: str = "", roles: list[str] | None = None,
                      by_id: str | None = None) -> Command:
        """Add one approval, which only a person can give. The requester can't approve their own command, nor can anyone
        it was reassigned to, and nobody can approve twice."""
        self._person(by, "approve")
        with self.db.transaction():
            cmd = self._pending(command_id)
            if _same(by, by_id, cmd.requested_by, cmd.requested_by_id):
                raise CommandError("the requester can't approve their own command")
            if any(_same(by, by_id, o.name, o.id) for o in cmd.owners):  # even one who has since handed it on
                raise CommandError(f"{by} has had this command handed to them, so someone else has to approve it")
            if any(_same(by, by_id, a.by, a.by_id) for a in cmd.approvals):
                raise CommandError(f"{by} already approved this command")
            have = roles if roles is not None else self.roles_of(by)
            if cmd.approvers and not set(have) & set(cmd.approvers):
                raise CommandError(f"approving needs one of the roles {cmd.approvers}")
            cmd.approvals.append(Approval(by=by, by_id=by_id, at=now(), note=note))
            self._save(cmd)
            approved = self._event(cmd, "approved", by, note=note, approvals=len(cmd.approvals), needed=cmd.approvals_needed)
        if len(cmd.approvals) >= cmd.approvals_needed:
            return await self._run(cmd, by, approved)
        return cmd

    async def reject(self, command_id: str, by: str, note: str = "") -> Command:
        self._person(by, "reject")
        with self.db.transaction():
            cmd = self._pending(command_id)
            cmd.state, cmd.reasons = CommandState.REJECTED, [f"rejected by {by}" + (f": {note}" if note else "")]
            self._save(cmd)
            self._event(cmd, "rejected", by, note=note)
        return cmd

    async def cancel(self, command_id: str, by: str, by_id: str | None = None) -> Command:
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
        with self.db.transaction():
            cmd = self._pending(command_id)
            if handover_id and cmd.owner == to and cmd.owners:
                return cmd  # the same handover again: its answer was lost
            if kind is ActorKind.PERSON and not _same(by, by_id, cmd.owner, cmd.owner_id):
                raise CommandError(f"only its owner, {cmd.owner}, can reassign a command")
            if owner is not None and owner != cmd.owner:
                raise CommandError(f"command {command_id} is {cmd.owner}'s, not {owner}'s")
            if to == cmd.owner:
                raise CommandError(f"command {command_id} is {to}'s already")
            if any(a.by == to for a in cmd.approvals):
                raise CommandError(f"{to} approved this command, so it can't be theirs too")
            before, cmd.owner, cmd.owner_id = cmd.owner, to, None  # a sign-in's id isn't known until they sign in here
            cmd.owners.append(Owner(name=to, at=now()))
            self._save(cmd)
            detail = {"from": before, "to": to} | ({"handover_id": handover_id} if handover_id else {})
            self._event(cmd, "reassigned", by, **detail)
        return cmd

    async def _run(self, cmd: Command, actor: str, cause: str) -> Command:
        """Check again (time has passed since the request), then hand the command to its adapter. ``cause`` is the
        event that let it run (its request, or the last approval); the outcome names the ``started`` event.

        The checks wait on others, and meanwhile the command can be approved once more, rejected, cancelled or expired.
        So whoever moves it out of ``pending`` first decides, and it reaches its adapter at most once."""
        _, reasons = await self._evaluate(cmd, now())
        with self.db.transaction():
            held = self._hold(cmd.id)
            cmd = self.get(cmd.id)  # with any approval that came in meanwhile
            if not held:
                return cmd
            if cmd.expires and now() > cmd.expires:
                reasons.append("its approval window closed")
            cmd.state, cmd.reasons = CommandState.BLOCKED if reasons else CommandState.RUNNING, reasons
            self._save(cmd)
            if reasons:
                self._event(cmd, "blocked", "helm", causation=cause, reasons=reasons)
                return cmd
            started = self._event(cmd, "started", actor, causation=cause, adapter=cmd.adapter)
        assert cmd.adapter is not None
        try:
            result = await self.adapters[cmd.adapter].execute(cmd)
        except Exception as e:  # any adapter failure is recorded; Helm never retries a command on its own
            with self.db.transaction():
                cmd.state, cmd.reasons = CommandState.FAILED, [f"{type(e).__name__}: {e}"]
                self._save(cmd)
                self._event(cmd, "failed", "helm", causation=started, error=cmd.reasons[0])
            return cmd
        with self.db.transaction():
            cmd.state, cmd.result = CommandState.SUCCEEDED, result
            self._save(cmd)
            self._event(cmd, "succeeded", "helm", causation=started, result=result)
        return cmd

    def expire(self, at: datetime | None = None) -> list[str]:
        """Expire every pending command past its approval window."""
        at = at or now()
        out: list[str] = []
        with self.db.transaction():
            for r in self.db.query("SELECT id, expires FROM helm_commands WHERE state = 'pending' AND expires < ?",
                                   (iso(at),)):
                if not self._hold(r["id"]):
                    continue
                cmd = self.get(r["id"])
                cmd.state = CommandState.EXPIRED
                self._save(cmd)
                self._event(cmd, "expired", "helm", expired_at=iso(parse_time(r["expires"])))
                out.append(cmd.id)
        return out
