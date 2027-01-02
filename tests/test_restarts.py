"""Starting equipment again, and the holds for work that stop it (areed145/relay#866)."""

from __future__ import annotations

from datetime import timedelta
from io import StringIO
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from rich.console import Console

from helm.app import create_app
from helm.bus import MemoryBus
from helm.console import command_view
from helm.db import Database, iso, now
from helm.models import Command, CommandState, Confirmation, ConfirmState, Expected
from helm.policy import Policy, Restart
from helm.reach import LatticeConfig, LatticeSites
from helm.second_person import weaker
from helm.service import CommandError, HelmService

from .conftest import calls, config
from .test_confirm import House

CHECKS = ["clear", "cause"]
WHY = "It tripped on a stuck drain, which is free now"
ABOVE = {"ent_SEAL": ["ent_UNIT", "ent_PLANT"], "ent_UNIT": ["ent_PLANT"], "ent_FAN": ["ent_PLANT"], "ent_PAD": ["ent_PLANT"],
         "ent_WELL": ["ent_PLANT"], "ent_PUMP": ["ent_WELL", "ent_PLANT"], "ent_COIL": ["ent_GRID"], "ent_GRID": [],
         "ent_PLANT": [], "ent_LIFT": ["ent_PLANT"], "ent_MOTOR": ["ent_LIFT", "ent_PLANT"]}
# the well and the lift's motor have their power from the pad, and the pad from a transformer that is part of the grid
FEEDS = [("ent_WELL", "ent_PAD"), ("ent_MOTOR", "ent_PAD"), ("ent_PAD", "ent_COIL")]
IS_NOW = {"ent_OLD": "ent_UNIT"}  # merged


def lattice(req: httpx.Request) -> httpx.Response:
    asked = req.url.path.removeprefix("/api/ns/field/")
    if asked == "ontology":
        return httpx.Response(200, json={"relations": {"powered_by": {}, "driven_by": {}}})
    if asked == "relations":
        rows = [{"from_entity": a, "to_entity": b} for a, b in FEEDS] if req.url.params["type"] == "powered_by" else []
        return httpx.Response(200, json={"total": len(rows), "relations": rows})
    what, _, kind = asked.removeprefix("entities/").partition("/")
    what = IS_NOW.get(what, what)
    if what not in ABOVE:
        return httpx.Response(404, json={"error": "unknown entity"})
    if kind == "tree":
        inside = [{"id": i, "children": [], "more": 0} for i, up in ABOVE.items() if what in up]
        return httpx.Response(200, json={"roots": [{"id": what, "children": inside, "more": 0}]})
    return httpx.Response(200, json={"id": what, "paths": [[{"id": i} for i in [*reversed(ABOVE[what]), what]]]})


def service(handler: Any = lattice, **restart: Any) -> HelmService:
    finder = LatticeSites(LatticeConfig(url="http://lattice", namespace="field"), httpx.MockTransport(handler))
    starts = {"name": "starts", "match": {"action": "unit.start"}, "approvers": ["owners"],
              "restart": {"ordinary_after": ["unit.stop"], "running": ["on"], "fed_by": ["powered_by", "driven_by"]} | restart}
    stops = {"name": "stops", "match": {"action": "unit.stop"}}
    return HelmService(config(policies=[starts, stops], roles={"adam": ["owners"], "bea": ["owners"], "dee": ["owners"]}),
                       Database("memory"), MemoryBus("helm", "lake"), finder=finder)


async def start(svc: HelmService, target: str = "ent_UNIT", by: str = "cal", **kw: Any) -> Command:
    return await svc.request(target, "unit.start", requested_by=by, **{"reason": WHY, "checked": CHECKS} | kw)


async def offers(target: str) -> list[str]:
    return ["unit.start"]


async def stop(svc: HelmService, target: str = "ent_UNIT", seen: ConfirmState | None = ConfirmState.CONFIRMED,
               was: str | None = "on") -> None:
    """Stop it, and have Helm see that it stopped."""
    c = await svc.request(target, "unit.stop", requested_by="cal")
    assert c.state is CommandState.SUCCEEDED
    c.confirmation = Confirmation(state=seen, expected=Expected(value="off"), until=c.updated, since=c.updated,
                                  was=was) if seen else None
    svc._save(c)


async def test_a_restart_takes_a_second_person_and_what_both_checked() -> None:
    svc = service()
    c = await start(svc, by="adam")
    assert c.restart is not None and c.state is CommandState.PENDING
    assert (c.restart.because, c.restart.people, c.approvals_needed) == ("Helm isn't what stopped it", 1, 1)
    with pytest.raises(CommandError, match="requester can't approve"):
        await svc.approve(c.id, "adam", checked=CHECKS)
    with pytest.raises(CommandError, match=r"check first and say so: Why it stopped is known and dealt with \(cause\)"):
        await svc.approve(c.id, "bea", checked=["clear"])
    done = await svc.approve(c.id, "bea", checked=CHECKS)
    assert done.state is CommandState.SUCCEEDED and done.approvals[0].checked == CHECKS
    rows = {r["event"]: r["detail"] for r in svc.audit.entries(c.id)}
    assert rows["requested"]["checked"] == rows["approved"]["checked"] == CHECKS
    await svc.outbox.flush()
    assert isinstance(svc.bus, MemoryBus)
    asked = next(e for e in svc.bus.published if e.kind == "control.command.requested")
    assert (asked.data["restart"], asked.data["people"]) == ("Helm isn't what stopped it", 1)


async def test_whoever_asks_says_why_it_stopped_and_what_they_checked() -> None:
    svc = service()
    c = await start(svc, reason=" ", checked=["clear"])
    assert c.state is CommandState.BLOCKED and len(c.reasons) == 2
    assert "say why it stopped" in c.reasons[0] and "(cause)" in c.reasons[1] and "(clear)" not in c.reasons[1]


async def test_an_agent_asks_and_two_people_look() -> None:
    svc = service()
    for who in ("agent:seer", "service:dispatch"):
        c = await start(svc, by=who, checked=CHECKS if who == "agent:seer" else [])  # its word isn't asked for
        assert c.restart is not None and (c.state, c.restart.people) == (CommandState.PENDING, 2)
        with pytest.raises(CommandError, match="only a person"):
            await svc.approve(c.id, "agent:other", checked=CHECKS)
        assert (await svc.approve(c.id, "bea", checked=CHECKS)).state is CommandState.PENDING
        with pytest.raises(CommandError, match="already approved"):
            await svc.approve(c.id, "bea", checked=CHECKS)
        assert (await svc.approve(c.id, "adam", checked=CHECKS)).state is CommandState.SUCCEEDED


async def test_a_start_right_after_a_stop_is_an_ordinary_one() -> None:
    svc = service()
    await stop(svc)
    c = await start(svc, reason="", checked=[])
    assert (c.restart, c.state) == (None, CommandState.SUCCEEDED)
    # it was started since, so if it stands still now, Helm isn't what stopped it
    assert (await start(svc)).restart is not None
    await stop(svc)
    for case, again in ((None, False), ("case_1", True)):  # and whoever is about to ask is told so
        said = await svc.preview("ent_UNIT", "unit.start", requested_by="adam", case_id=case)
        assert (said["restart"] is not None) is again
        svc.adapters["house"].offers = offers  # type: ignore[attr-defined]
        [offer] = await svc.actions("ent_UNIT", "adam", case_id=case)
        assert (offer["restart"] is not None) is again
    assert (await start(svc, case_id="case_1")).restart is not None


async def test_a_stop_that_failed_or_a_hold_since_makes_it_a_restart() -> None:
    svc = service()
    for what in ({"target": "ent_UNIT"}, {"site": "lake"}, {"target": "ent_SEAL", "for_work": True},
                 {"target": "ent_PLANT", "for_work": True}, {"target": "ent_OLD"}):
        svc.db.execute("DELETE FROM helm_holds")
        await stop(svc)
        hold = await svc.hold("adam", reason="wait", **what)  # type: ignore[arg-type]
        await svc.lift(hold.id, "adam", "done")
        c = await start(svc)
        assert c.restart is not None, what
    svc.db.execute("DELETE FROM helm_holds")
    await stop(svc)
    other = await svc.hold("adam", target="ent_FAN", for_work=True)
    await svc.lift(other.id, "adam", "done")
    assert (await start(svc)).restart is None
    await stop(svc)
    svc.db.execute("UPDATE helm_commands SET body = replace(body, '\"succeeded\"', '\"failed\"') WHERE body LIKE '%unit.stop%'")
    assert (await start(svc)).restart is not None


@pytest.mark.parametrize(("seen", "was"), [
    (None, "on"), (ConfirmState.WAITING, "on"), (ConfirmState.UNCONFIRMED, "on"), (ConfirmState.CONFIRMED, "off"),
    (ConfirmState.CONFIRMED, "tripped"), (ConfirmState.CONFIRMED, None)])
async def test_a_stop_that_stopped_nothing_makes_no_ordinary_start(seen: ConfirmState | None, was: str | None) -> None:
    svc = service()  # it tripped, and someone presses Stop and then Start
    for by in ("adam", "agent:seer"):
        await stop(svc, seen=seen, was=was)
        c = await start(svc, by=by)
        assert c.state is CommandState.PENDING and c.restart is not None and "didn't see" in c.restart.because


@pytest.mark.parametrize(("before", "quality", "ordinary"), [
    ("unlocked", "good", True), ("locked", "good", False), ("tripped", "good", False), ("unlocked", "uncertain", False),
    (None, "good", False)])
async def test_what_it_was_before_the_stop_is_what_relay_had(before: str | None, quality: str, ordinary: bool) -> None:
    """The whole way, with a pretend house: lock.lock stands for the stop, and lock.unlock for the start."""
    house = House()
    house.svc.policies.policies.insert(0, Policy.model_validate({
        "name": "starts", "match": {"action": "lock.unlock"},
        "restart": {"ordinary_after": ["lock.lock"], "running": ["unlocked"]}}))
    house.svc.policies._interlocks["starts"] = []
    if before is None:
        house.bus.last = {}
    else:
        house.say(before, quality)
    stopped = await house.ask()
    house.say("locked")
    await house.svc.confirm(now() + timedelta(seconds=31))
    assert house.now(stopped)[0] is ConfirmState.CONFIRMED
    c = await house.ask("lock.unlock")
    assert (c.restart is None) is ordinary, c


async def test_a_stop_counts_for_a_while_only_and_by_any_id() -> None:
    svc = service()
    await stop(svc)
    svc.db.execute("UPDATE helm_audit SET at = ? WHERE event = 'started'", (iso(now() - timedelta(minutes=61)),))
    assert (await start(svc, "ent_FAN", by="adam")).restart is not None
    assert (await start(svc)).restart is not None
    svc = service()
    await stop(svc, "ent_OLD")
    assert (await start(svc)).restart is None  # and now it runs
    assert (await start(svc, "ent_OLD")).restart is not None


async def test_own_approval_does_not_count_for_a_restart() -> None:
    svc = service()
    svc.policies.policies[0] = svc.policies.policies[0].model_copy(update={"approvals": 1, "own_approval": ["ent_UNIT"]})
    c = await start(svc, by="adam")
    assert not c.own_approval
    with pytest.raises(CommandError, match="requester can't approve"):
        await svc.approve(c.id, "adam", checked=CHECKS)
    said = await svc.preview("ent_UNIT", "unit.start", requested_by="adam")
    assert (said["own_approval"], said["approvals_needed"], said["restart"]["people"]) == (False, 1, 1)
    assert [c["id"] for c in said["restart"]["checks"]] == CHECKS


@pytest.mark.parametrize(("worked_on", "says"), [
    ("ent_UNIT", "ent_UNIT is on hold by cal for work on it"), ("ent_SEAL", "(ent_SEAL is part of ent_UNIT)"),
    ("ent_PLANT", "(ent_UNIT is part of it)")])
async def test_nothing_starts_while_someone_works_on_it_or_in_it(worked_on: str, says: str) -> None:
    svc = service()
    hold = await svc.hold("cal", target=worked_on, for_work=True)
    c = await start(svc, by="adam")
    assert c.state is CommandState.BLOCKED and says in c.reasons[0]
    if worked_on == "ent_SEAL":  # a stop isn't a start, so only what was held before this holds it
        await stop(svc)
        svc.db.execute("DELETE FROM helm_audit WHERE event = 'started'")
    await svc.lift(hold.id, "cal", "clear")
    assert (await start(svc, by="adam")).state is CommandState.PENDING


async def test_what_feeds_the_equipment_is_not_started_either() -> None:
    svc = service()
    waits = await start(svc, "ent_GRID", by="adam")
    await svc.hold("cal", target="ent_PUMP", for_work=True, reason="new impeller")  # it is in the well
    for feeds in ("ent_PAD", "ent_COIL", "ent_GRID"):
        c = await start(svc, feeds, by="adam")
        assert c.reasons == [f"ent_PUMP is on hold by cal for work on it: new impeller ({feeds} feeds it)"]
        await stop(svc, feeds)  # that is how it is made safe
    assert (await start(svc, "ent_UNIT", by="adam")).state is CommandState.PENDING  # it feeds nothing there
    await svc.hold("cal", target="ent_LIFT", for_work=True)  # and in this one it is a part of it that has its power from there
    assert len((await start(svc, "ent_PAD", by="adam")).reasons) == 2
    with pytest.raises(CommandError, match="ent_GRID feeds it"):  # also for one that waited already
        await svc.approve(waits.id, "bea", checked=CHECKS)
    [row] = await svc.shown([svc.get(waits.id)])
    assert [h["by"] for h in row["holds"]] == ["cal", "cal"]


async def test_not_knowing_what_feeds_it_counts_as_held() -> None:
    def silent(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503) if req.url.path.endswith("relations") else lattice(req)

    for svc in (service(silent), service(fed_by=["powerd_by"])):  # no answer, and no such relation
        await svc.hold("cal", target="ent_WELL", for_work=True)
        c = await start(svc, "ent_FAN")
        assert c.state is CommandState.BLOCKED and "can't tell whether ent_FAN feeds it" in c.reasons[0]
    await stop(svc, "ent_FAN")  # and a policy that says nothing of a restart is as it was


async def test_someone_elses_hold_for_work_comes_off_with_two_people() -> None:
    svc = service()
    hold = await svc.hold("cal", target="ent_SEAL", for_work=True)
    first = await svc.lift(hold.id, "adam", "cal went home", override=True)
    assert first.lifted_at is None and first.override_asked is not None and first.override_asked.by == "adam"
    assert (await svc.lift(hold.id, "adam", "really", override=True)).lifted_at is None  # one person asking twice is one
    [shown] = await svc.shown_holds(svc.holds.active())
    assert shown["two_to_override"] is True and shown["override_asked"]["reason"] == "cal went home"
    assert (await start(svc, by="adam")).state is CommandState.BLOCKED
    with pytest.raises(CommandError, match="only a person"):
        await svc.lift(hold.id, "agent:seer", "fine", override=True)
    out = await svc.lift(hold.id, "bea", "I walked it down", override=True)
    assert out.overridden and (out.lifted_by, out.lift_reason) == ("bea", "I walked it down")
    await svc.outbox.flush()
    assert isinstance(svc.bus, MemoryBus)
    told = [e for e in svc.bus.published if e.kind.startswith("control.hold.over")]
    assert [e.kind for e in told] == ["control.hold.override_asked", "control.hold.overridden"]
    assert all(e.data["placed_by"] == "cal" for e in told) and told[1].data["asked_by"] == "adam"
    assert [r["event"] for r in svc.audit.entries(hold.id)] == ["hold_placed", "hold_override_asked", "hold_overridden"]


async def test_the_first_persons_word_lapses_and_the_owner_still_lifts_their_own() -> None:
    svc = service()
    hold = await svc.hold("cal", target="ent_SEAL", for_work=True)
    first = await svc.lift(hold.id, "adam", "cal went home", override=True)
    assert first.override_asked is not None
    first.override_asked.at -= timedelta(hours=25)
    assert svc.holds.keep(first)
    [shown] = await svc.shown_holds(svc.holds.active())
    assert shown["override_asked"] is None
    second = await svc.lift(hold.id, "bea", "cal is away", override=True)
    assert second.lifted_at is None and second.override_asked is not None and second.override_asked.by == "bea"
    mine = await svc.lift(hold.id, "cal", "I'm clear")
    assert mine.lifted_by == "cal" and not mine.overridden


async def test_one_asked_for_before_the_policy_said_so_is_asked_for_again() -> None:
    svc = service()
    with_it = svc.policies.policies[0]
    svc.policies.policies[0] = with_it.model_copy(update={"restart": None, "approvals": 1})
    c = await start(svc)
    assert c.restart is None and c.state is CommandState.PENDING
    svc.policies.policies[0] = with_it
    out = await svc.approve(c.id, "bea")
    assert out.state is CommandState.BLOCKED and "so ask again" in out.reasons[0] and calls(svc) == []


def test_over_http() -> None:
    svc = service()
    http = TestClient(create_app(svc.cfg, svc))
    body = {"target": "ent_UNIT", "action": "unit.start", "requested_by": "adam", "reason": WHY}
    assert http.post("/commands", json=body).json()["state"] == "blocked"
    cmd = http.post("/commands", json=body | {"checked": CHECKS}).json()
    assert cmd["restart"]["people"] == 1
    assert http.post(f"/commands/{cmd['id']}/approve", json={"by": "bea"}).status_code == 409
    assert http.post(f"/commands/{cmd['id']}/approve", json={"by": "bea", "checked": CHECKS}).json()["state"] == "succeeded"
    hold = http.post("/holds", json={"target": "ent_SEAL", "for_work": True, "by": "cal"}).json()
    lift = f"/holds/{hold['id']}/lift"
    first = http.post(lift, json={"by": "adam", "reason": "cal went home", "override": True})
    assert (first.status_code, first.json()["lifted_at"]) == (202, None)
    second = http.post(lift, json={"by": "bea", "reason": "nobody there", "override": True})
    assert (second.status_code, second.json()["overridden"]) == (200, True)


def test_what_is_looser() -> None:
    def policy(**kw: Any) -> Policy:
        return Policy.model_validate({"name": "starts", "approvers": ["owners"]} | kw)

    had = policy(restart={"fed_by": ["powered_by"]})
    assert weaker(had, had) == [] and weaker(policy(), had) == []
    assert weaker(had, policy()) == ["doesn't take a second person to start it again"]
    assert "is approved by others" in weaker(had, policy(approvers=[], restart={"fed_by": ["powered_by"]}))
    looser = weaker(had, policy(restart={"checks": {"clear": "Fine"}, "ordinary_after": ["*"], "running": ["off"]}))
    assert len(looser) == 5, looser
    with pytest.raises(ValueError, match="needs running"):
        Restart(ordinary_after=["unit.stop"])
    with pytest.raises(ValueError, match="in quotes"):
        Restart(running=[True])
    with pytest.raises(ValueError, match="empty"):
        Restart(running=[None])
    with pytest.raises(ValueError, match="at least one check"):
        Restart(checks={})
    with pytest.raises(ValueError, match="by name"):
        Restart(fed_by=["a,b"])


async def test_the_console_says_what_to_check_first() -> None:
    svc = service()
    c = await start(svc)
    out = Console(width=100, record=True, file=StringIO())
    out.print(command_view(svc.get(c.id).model_dump(mode="json")))
    said = out.export_text()
    assert "this starts it again (Helm isn't what stopped it)" in said and "Everybody is clear of it" in said
