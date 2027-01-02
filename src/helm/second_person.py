"""A second person before an important policy is loosened (areed145/relay#748).

A policy is what stands between a request and the equipment, so a site lists those that one person can't loosen, in the node's
file or in its setup::

    second_person:
      policies: [shut-in, "gas-*"]   # by name, with wildcards
      role: supervisor               # who agrees (default: whoever may change a setup)

Nothing is listed unless a site says so. Then a setup that loosens a listed policy, puts another before it, gives somebody a role
that approves under it, or takes it off the list waits until two *people* want it. A service may ask, and then two people agree.
Until then the old setup holds, and after 24 hours the change lapses. What only makes a policy stricter is done at once.

Whoever can edit the node's file or its database isn't stopped, and this never replaces a site's own management of change.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from fnmatch import fnmatchcase
from typing import Any

from pydantic import BaseModel, Field
from relay import new_id

from .db import Database, dumps, iso, loads, now
from .models import ActorKind
from .policy import Limit, Policy, Restart
from .settings import Model, parse_duration

WAITS = timedelta(hours=24)  # a change that nobody answered for this long lapses
LONG = 500  # characters in a reason

DDL = """
CREATE TABLE IF NOT EXISTS helm_waiting_changes (
  id      TEXT PRIMARY KEY,
  site    TEXT NOT NULL UNIQUE,
  title   TEXT NOT NULL,
  does    TEXT NOT NULL,
  setup   TEXT,
  was     TEXT,
  only_at TEXT,
  role    TEXT,
  by      TEXT NOT NULL,
  by_id   TEXT,
  at      TEXT NOT NULL,
  why     TEXT NOT NULL,
  lapses  TEXT NOT NULL,
  agreed  TEXT NOT NULL
)
"""

Same = Callable[[str, str | None, str, str | None], bool]


class SecondPersonConfig(Model):
    """What it takes two people to loosen."""

    policies: list[str] = Field(default_factory=list, description="Policies by name, with wildcards")
    role: str | None = Field(None, min_length=1, description="Who agrees; whoever may change a setup, when left out")

    def has(self, policy: str) -> bool:
        return any(fnmatchcase(policy, p) for p in self.policies)


class WaitingChange(BaseModel):
    """A change to a site's setup that one person can't make alone, until enough people want it."""

    id: str
    what: str = "setup"
    target: str = Field(description="The site whose setup it is")
    title: str = Field(description="What it would do, in words")
    does: list[str] = Field(description="Everything it would loosen")
    site: str
    role: str | None = Field(None, description="Who agrees; whoever may change a setup, when null")
    by: str
    at: datetime
    why: str
    lapses: datetime = Field(description="When it is dropped without a yes")
    agreed: list[str] = Field(default_factory=list)
    needs: int = Field(description="How many more people have to agree")


class Asked(Exception):
    """Nothing was changed: it waits for a second person. Not an error, since it isn't refused."""

    def __init__(self, waiting: WaitingChange) -> None:
        self.waiting = waiting
        super().__init__(f"it waits: {waiting.needs} more {'person has' if waiting.needs == 1 else 'people have'} to agree")


# -- what loosens a policy -----------------------------------------------------------------------------------------
def _limit(name: str, had: Limit | None, new: Limit) -> str | None:
    if had is None:
        return f"takes {name}"
    low = had.min is not None and not (new.min is not None and new.min >= had.min)  # so that one that is no number is looser
    high = had.max is not None and not (new.max is not None and new.max <= had.max)
    more = had.allowed is not None and (new.allowed is None or any(v not in had.allowed for v in new.allowed))
    return f"allows more of {name}" if low or high or more or had.required and not new.required else None


def _restart(had: Restart | None, new: Restart | None) -> list[str]:
    if had is None:
        return []
    if new is None:
        return ["doesn't take a second person to start it again"]
    out = [f"doesn't ask for the check {k!r}" for k in had.checks if k not in new.checks]
    out += [f"words the check {k!r} another way" for k, v in had.checks.items() if k in new.checks and new.checks[k] != v]
    out += [f"takes a start after {a} for an ordinary one" for a in new.ordinary_after if a not in had.ordinary_after]
    out += [f"takes {v!r} for running" for v in new.running if v not in had.running]
    if new.ordinary_after and parse_duration(new.ordinary_within) > parse_duration(had.ordinary_within):
        out.append("takes a start for an ordinary one for longer")
    return out + [f"starts what feeds equipment ({r}) while someone works on it" for r in had.fed_by if r not in new.fed_by]


def weaker(had: Policy, new: Policy) -> list[str]:
    """How a policy is looser than it was, each in a few words. Empty when it is as it was, or only stricter."""
    out = ["is for other commands"] if had.match != new.match else []
    if new.approvals < had.approvals:
        out.append(f"takes {new.approvals} approvals, not {had.approvals}")
    if (had.approvals or had.restart) and had.approvers and (not new.approvers or set(new.approvers) - set(had.approvers)):
        out.append("is approved by others")
    if more := set(new.own_approval) - set(had.own_approval):
        out.append(f"lets people approve their own for {', '.join(sorted(more))}")
    out += [x for name, lim in new.limits.items() if (x := _limit(name, had.limits.get(name), lim))]
    out += [f"doesn't need {n} any more" for n, lim in had.limits.items() if lim.required and n not in new.limits]
    if gone := [i for i in had.interlocks if i not in new.interlocks]:
        out.append(f"has another or no interlock {', '.join(str(i.get('type')) for i in gone)}")
    if had.max_per_hour is not None and (new.max_per_hour is None or new.max_per_hour > had.max_per_hour):
        out.append("may run more often")
    if parse_duration(new.expires) > parse_duration(had.expires):
        out.append("waits longer for its approval")
    out += _restart(had.restart, new.restart)
    if had.confirm != new.confirm:
        out.append("is confirmed another way")
    return out


PLACES = ("namespace", "place", "hierarchy")  # what says which targets are at a site


def loosens(had: dict[str, Any] | None, new: dict[str, Any] | None, site: str, file: SecondPersonConfig | None = None,
            files: Sequence[Policy] = (), usual: Mapping[str, str] | None = None) -> list[str]:
    """What a site's setup, as it is stored, would loosen of what the one before it listed, or the node's ``file`` does, whose
    own policies are ``files``. ``file`` is None for a site that isn't real, and doesn't become so,
    and ``usual`` has what the ``PLACES`` are when left out."""
    here, had, new = had is not None, had or {}, new or {}
    own = SecondPersonConfig.model_validate(had.get("second_person") or {})
    lists = [x for x in (own, file) if x and x.policies]
    # the file's own policies for that very site can be got around before its first setup too
    here = here or any(file and file.has(p.name) and p.match.site == site for p in files)
    if not lists or not here and new.get("exercise"):  # a new exercise has people of its own, and nothing real
        return []
    out = ["all of it is an exercise"] if new.get("exercise") and not had.get("exercise") else []
    if here and new:
        said = [{k: x.get(k) or (usual or {}).get(k) for k in PLACES} for x in (had, new)]
        out += [f"it is somewhere else in Lattice ({k})" for k in PLACES if said[0][k] != said[1][k]]
    if own.policies:
        now_ = SecondPersonConfig.model_validate(new.get("second_person") or {})
        out += [f"{p!r} is off the list" for p in own.policies if p not in now_.policies]
        out += ["somebody else agrees"] if now_.role != own.role else []
    before, after = ([Policy.model_validate(p) for p in x.get("policies") or []] for x in (had, new))
    is_now = {p.name: p for p in after}
    approve: set[str] = {x.role for x in lists if x.role}
    approve |= {r for p in files if file and file.has(p.name) and (p.approvals or p.restart) for r in p.approvers}
    for i, p in enumerate(before):
        if not any(x.has(p.name) for x in lists):
            continue
        if (q := is_now.get(p.name)) is None:
            out.append(f"{p.name!r} is gone")
            continue
        out += [f"{p.name!r} {x}" for x in weaker(p, q)]
        first = [(x.name, x.match) for x in before[:i]]
        out += [f"{x.name!r} decides before {p.name!r}" for x in after[: after.index(q)] if (x.name, x.match) not in first]
        approve |= set(q.approvers) if q.approvals or q.restart else set()

    def plain(held: Iterable[str]) -> set[str]:  # owner@pad is owner at pad, which is all that a role in its setup is
        return {r.removesuffix(f"@{site}") for r in held}

    made_up = had.get("exercise") and not new.get("exercise")  # roles of an exercise count for nothing real
    roles = {} if made_up else had.get("roles") or {}
    for person, held in (new.get("roles") or {}).items():
        if got := sorted(plain(held) & plain(approve) - plain(roles.get(person) or [])):
            out.append(f"{person} gets the role {', '.join(got)}")
    return out


# -- what waits ----------------------------------------------------------------------------------------------------
class ChangeStore:
    """The setups that wait for a second person, one a site."""

    def __init__(self, db: Database, same: Same) -> None:
        self.db, self.same = db, same
        db.script(DDL)

    def needs(self, r: dict[str, Any]) -> int:
        """How many more people have to want it. Nobody counts twice, whatever they are called."""
        people: list[tuple[str, str | None]] = []
        for name, id_ in [(r["by"], r["by_id"]), *((a["by"], a["by_id"]) for a in loads(r["agreed"]))]:
            if ActorKind.of(name) is ActorKind.PERSON and not any(self.same(name, id_, *p) for p in people):
                people.append((name, id_))
        return max(2 - len(people), 0)

    def shown(self, r: dict[str, Any]) -> WaitingChange:
        about = {k: r[k] for k in ("id", "title", "site", "role", "by", "at", "why", "lapses")}
        agreed = [a["by"] for a in loads(r["agreed"])]
        return WaitingChange(target=r["site"], does=loads(r["does"]), agreed=agreed, needs=self.needs(r), **about)

    def rows(self) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM helm_waiting_changes WHERE lapses > ? ORDER BY at, id", (iso(now()),))

    def late(self, at: datetime) -> list[dict[str, Any]]:
        return self.db.query("SELECT * FROM helm_waiting_changes WHERE lapses <= ?", (iso(at),))

    def get(self, change_id: str) -> dict[str, Any]:
        r = next((r for r in self.rows() if r["id"] == change_id), None)
        if r is None:
            raise LookupError(f"no change {change_id!r} is waiting: it was answered, or it lapsed")
        return r

    def drop(self, change_id: str) -> bool:
        """False when somebody else answered it first."""
        return bool(self.db.execute("DELETE FROM helm_waiting_changes WHERE id = ?", (change_id,)))

    def agree(self, r: dict[str, Any]) -> None:
        self.db.execute("UPDATE helm_waiting_changes SET agreed = ? WHERE id = ?", (r["agreed"], r["id"]))

    def add(self, site: str, setup: dict[str, Any] | None, was: dict[str, Any] | None, does: Sequence[str], by: str,
            by_id: str | None, why: str, role: str | None, only: list[str] | None) -> dict[str, Any]:
        t = now()
        more = f", and {len(does) - 3} more" if len(does) > 3 else ""
        what = f"{'Change' if setup is not None else 'Take away'} {site}'s setup: {'; '.join(does[:3])}{more}"
        row = {"id": f"change_{new_id()}", "site": site, "title": what, "does": dumps(list(does)),
               "setup": dumps(setup) if setup is not None else None, "was": dumps(was),
               "only_at": dumps(only) if only is not None else None,
               "role": role, "by": by, "by_id": by_id, "at": iso(t), "why": why, "lapses": iso(t + WAITS), "agreed": "[]"}
        self.db.execute("DELETE FROM helm_waiting_changes WHERE site = ?", (site,))
        self.db.execute(f"INSERT INTO helm_waiting_changes ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                        list(row.values()))
        return row
