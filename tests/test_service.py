from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import pytest

from helm.bus import MemoryBus
from helm.db import Database, now
from helm.models import CommandState
from helm.policy import Limit, Policy, check_limits
from helm.service import CommandError, HelmService

from .conftest import calls, config


async def test_no_approval_runs_at_once(svc: HelmService) -> None:
    c = await svc.request("ent_PORCH", "light.turn_on", {"brightness_pct": 40}, requested_by="seer")
    assert c.state is CommandState.SUCCEEDED and c.policy == "lights" and c.adapter == "house"
    assert calls(svc) == [{"target": "ent_PORCH", "action": "light.turn_on", "params": {"brightness_pct": 40}}]


async def test_approvals(svc: HelmService) -> None:
    c = await svc.request("ent_DOOR", "lock.unlock", requested_by="adam", reason="plumber")
    assert c.state is CommandState.PENDING and c.approvals_needed == 2
    with pytest.raises(CommandError, match="own command"):
        await svc.approve(c.id, "adam")
    with pytest.raises(CommandError, match="roles"):
        await svc.approve(c.id, "cal")
    c = await svc.approve(c.id, "bea")
    assert c.state is CommandState.PENDING and calls(svc) == []
    with pytest.raises(CommandError, match="already"):
        await svc.approve(c.id, "bea")
    c = await svc.approve(c.id, "dee", roles=["owners"])
    assert c.state is CommandState.SUCCEEDED and len(calls(svc)) == 1
    with pytest.raises(CommandError):
        await svc.reject(c.id, "bea", "no")


@pytest.mark.parametrize("by", ["agent:seer", "Agent:Seer", " agent:seer", "agent", "service:dispatch", " "])
async def test_only_a_person_decides_whatever_the_policy_says(by: str) -> None:
    # "any second person": approvals without approver roles
    anyone = HelmService(config(policies=[{"name": "any", "approvals": 1}]), Database("memory"), MemoryBus("helm", "lake"))
    c = await anyone.request("ent_CCR", "lighting.step", requested_by="cat")
    for decide in (anyone.approve, anyone.reject):
        with pytest.raises(CommandError, match="person"):
            await decide(c.id, by, "why")
    # not even with a role that may approve
    with pytest.raises(CommandError, match="person"):
        await anyone.approve(c.id, by, roles=["owners"])
    assert anyone.get(c.id).state is CommandState.PENDING and calls(anyone) == []
    assert [e["event"] for e in anyone.audit.entries(c.id)] == ["requested"]
    assert (await anyone.approve(c.id, "dee")).state is CommandState.SUCCEEDED


async def test_a_rejection_says_who_and_why(svc: HelmService) -> None:
    c = await svc.request("ent_DOOR", "lock.unlock", requested_by="adam")
    for blank in ("", "  "):
        with pytest.raises(CommandError, match="say why"):
            await svc.reject(c.id, "bea", blank)
    assert svc.get(c.id).state is CommandState.PENDING
    out = await svc.reject(c.id, "bea", " the door is stuck ")
    assert out.state is CommandState.REJECTED and out.reasons == ["rejected by bea: the door is stuck"]
    last = svc.audit.entries(c.id)[-1]
    assert (last["event"], last["actor"], last["detail"]["note"]) == ("rejected", "bea", "the door is stuck")
    sent = svc.outbox.history(c.id)[-1]
    assert sent["actor"] == "bea" and "the door is stuck" in str(sent)


async def test_only_someone_who_could_approve_a_command_rejects_it(svc: HelmService) -> None:
    """A no from someone who couldn't say yes would take the decision from whoever has it (#16)."""
    c = await svc.request("ent_DOOR", "lock.lock", requested_by="adam")
    for who, why in (("cal", "needs one of the roles.*Anyone can put it on hold"),
                     ("adam", "the requester can't approve.*you can cancel it")):
        with pytest.raises(CommandError, match=f"can reject it: .*{why}"):
            await svc.reject(c.id, who, "no")
    assert svc.get(c.id).state is CommandState.PENDING
    await svc.hold("cal", command_id=c.id)  # what cal does instead
    assert (await svc.reject(c.id, "dee", "no", roles=["owners"])).state is CommandState.REJECTED


async def test_reject_cancel_expire(svc: HelmService) -> None:
    a = await svc.request("ent_DOOR", "lock.lock", requested_by="adam")
    assert (await svc.reject(a.id, "bea", "not now")).state is CommandState.REJECTED
    b = await svc.request("ent_DOOR", "lock.lock", requested_by="adam")
    with pytest.raises(CommandError):
        await svc.cancel(b.id, "bea")
    assert (await svc.cancel(b.id, "adam")).state is CommandState.CANCELLED
    c = await svc.request("ent_DOOR", "lock.lock", requested_by="adam")
    assert svc.expire() == []
    assert svc.expire(now() + timedelta(hours=2)) == [c.id]
    assert svc.get(c.id).state is CommandState.EXPIRED and calls(svc) == []


async def test_a_command_runs_once_and_a_no_during_the_checks_wins(svc: HelmService, monkeypatch: pytest.MonkeyPatch) -> None:
    c = await svc.request("ent_DOOR", "lock.unlock", requested_by="cal")
    r = await svc.request("ent_DOOR", "lock.unlock", requested_by="cal")
    x = await svc.request("ent_DOOR", "lock.unlock", requested_by="cal")
    e = await svc.request("ent_DOOR", "lock.unlock", requested_by="cal")
    checks = svc.policies.checks

    async def slow(*a: Any) -> list[str]:
        await asyncio.sleep(0.02)
        return await checks(*a)

    monkeypatch.setattr(svc.policies, "checks", slow)
    owners = {"roles": ["owners"]}
    await asyncio.gather(*(svc.approve(c.id, who, **owners) for who in ("adam", "bea", "dee")))
    assert len(calls(svc)) == 1 and svc.get(c.id).state is CommandState.SUCCEEDED
    assert [a.by for a in svc.get(c.id).approvals] == ["adam", "bea", "dee"]
    assert [a["event"] for a in svc.audit.entries(c.id)].count("started") == 1

    async def expire() -> None:
        svc.expire(now() + timedelta(hours=2))

    for cmd, no, state in ((r, lambda: svc.reject(r.id, "dee", "no", **owners), CommandState.REJECTED),
                           (x, lambda: svc.cancel(x.id, "cal"), CommandState.CANCELLED), (e, expire, CommandState.EXPIRED)):
        await svc.approve(cmd.id, "adam", **owners)
        out = await asyncio.gather(svc.approve(cmd.id, "bea", **owners), no())
        assert out[0].state is state and svc.get(cmd.id).state is state
    assert len(calls(svc)) == 1


async def test_a_window_that_closes_during_the_checks_stops_the_command(
    svc: HelmService, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = await svc.request("ent_DOOR", "lock.unlock", requested_by="cal")
    await svc.approve(c.id, "adam", roles=["owners"])
    checks, started = svc.policies.checks, now()

    async def slow(*a: Any) -> list[str]:
        monkeypatch.setattr("helm.service.now", lambda: started + timedelta(hours=2))
        return await checks(*a)

    monkeypatch.setattr(svc.policies, "checks", slow)
    out = await svc.approve(c.id, "bea", roles=["owners"])
    assert out.state is CommandState.BLOCKED and "approval window closed" in out.reasons[0] and calls(svc) == []


async def test_a_decision_on_a_command_another_helm_just_ran_is_refused(
    svc: HelmService, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = await svc.request("ent_DOOR", "lock.unlock", requested_by="cal")
    await svc.approve(c.id, "adam", roles=["owners"])
    stale = svc.get(c.id)
    await svc.approve(c.id, "bea", roles=["owners"])
    with monkeypatch.context() as m:
        m.setattr(svc, "get", lambda _: stale.model_copy(deep=True))  # what a second process read just before
        for no in (svc.approve(c.id, "dee", roles=["owners"]), svc.reject(c.id, "dee", "no", roles=["owners"]),
                   svc.cancel(c.id, "cal")):
            with pytest.raises(CommandError):
                await no
    assert svc.get(c.id).state is CommandState.SUCCEEDED and len(calls(svc)) == 1


async def test_blocked_by_limits_interlocks_rate_and_default_deny(svc: HelmService) -> None:
    hot = await svc.request("ent_T", "climate.set_temperature", {"temperature": 30}, requested_by="seer")
    assert hot.state is CommandState.BLOCKED and "above the limit 26" in hot.reasons[0]
    valve = await svc.request("ent_V", "valve.close", requested_by="seer")
    assert valve.reasons == ["plant in maintenance"]
    nothing = await svc.request("ent_X", "siren.on", requested_by="seer")
    assert nothing.reasons == ["no policy allows this command"]
    for _ in range(2):
        ok = await svc.request("ent_T", "climate.set_temperature", {"temperature": 20}, requested_by="s")
        assert ok.state is CommandState.SUCCEEDED
    third = await svc.request("ent_T", "climate.set_temperature", {"temperature": 20}, requested_by="s")
    assert third.state is CommandState.BLOCKED and "per hour" in third.reasons[0]
    assert len(calls(svc)) == 2


@pytest.mark.parametrize(("action", "params", "named"), [
    ("climate.set_temperature", {"temperature": 20, "target_temp_high": 40}, "target_temp_high"),
    ("lock.unlock", {"entity": "lock.other"}, "entity"),
])
async def test_a_param_the_policy_does_not_list_is_refused(
        svc: HelmService, action: str, params: dict[str, Any], named: str) -> None:
    c = await svc.request("ent_T", action, params, requested_by="seer")
    assert c.state is CommandState.BLOCKED and calls(svc) == []
    assert c.reasons == [f"the policy doesn't list {named} under limits, so it can't be sent"]


def test_a_policy_without_limits_allows_no_params() -> None:
    policy = Policy(name="fans")
    assert check_limits(policy, {}) == []
    assert check_limits(policy, {"percentage": 50}) == ["the policy doesn't list percentage under limits, so it can't be sent"]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "20", True, None])
def test_only_a_number_is_within_a_minimum_and_a_maximum(value: Any) -> None:
    policy = Policy(name="heat", limits={"temperature": Limit(min=15, max=26)})
    assert check_limits(policy, {"temperature": value}) == [f"temperature={value!r} is not a number"]


def test_a_number_too_big_for_a_float_is_above_the_limit() -> None:
    [why] = check_limits(Policy(name="heat", limits={"temperature": Limit(min=15, max=26)}), {"temperature": 10**400})
    assert why.endswith("is above the limit 26")


async def test_preview_changes_nothing(svc: HelmService) -> None:
    p = await svc.preview("ent_T", "climate.set_temperature", {"temperature": 10})
    assert p["allowed"] is False and p["policy"] == "thermostat" and p["would"]["params"] == {"temperature": 10}
    ok = await svc.preview("ent_DOOR", "lock.unlock")
    assert ok["allowed"] is True and ok["approvals_needed"] == 2
    assert svc.commands() == [] and calls(svc) == []


async def test_failure_is_recorded(svc: HelmService) -> None:
    class Boom:
        name = "boom"

        async def dry_run(self, cmd: object) -> dict[str, object]:
            return {}

        async def execute(self, cmd: object) -> dict[str, object]:
            raise RuntimeError("relay stuck")

    svc.adapters["house"] = Boom()
    c = await svc.request("ent_PORCH", "light.turn_on", requested_by="seer")
    assert c.state is CommandState.FAILED and "relay stuck" in c.reasons[0]


async def test_audit_chain_and_events(svc: HelmService) -> None:
    c = await svc.request("ent_PORCH", "light.turn_off", requested_by="seer")
    events = [e["event"] for e in svc.audit.entries(c.id)]
    assert events == ["requested", "started", "succeeded"]
    assert svc.audit.verify()["ok"] is True
    svc.db.execute("UPDATE helm_audit SET actor = 'someone else' WHERE seq = 2")
    assert svc.audit.verify() == {"ok": False, "rows": 1, "broken_at": 2}
    await svc.outbox.flush()
    assert [e.kind for e in svc.bus.published] == [  # type: ignore[attr-defined]
        "control.command.requested", "control.command.started", "control.command.succeeded"]


async def test_command_events_name_their_cause(svc: HelmService) -> None:
    def causes() -> list[tuple[str, str, str | None]]:
        rows = svc.db.query("SELECT kind, id, causation FROM helm_events ORDER BY seq")
        return [(r["kind"].split(".")[-1], r["id"], r["causation"]) for r in rows]

    # requested by a Dispatch step that acted on event ev_1; runs at once (no approvals needed)
    await svc.request("ent_PORCH", "light.turn_on", requested_by="dispatch", causation="ev_1")
    (req, rid, rc), (st, sid, sc), (ok, _, oc) = causes()
    assert (req, rc) == ("requested", "ev_1") and (st, sc) == ("started", rid) and (ok, oc) == ("succeeded", sid)

    # a person's request needs two approvals: the request has no message cause, the run follows the last approval
    c = await svc.request("ent_DOOR", "lock.unlock", requested_by="cal")
    await svc.approve(c.id, "adam")
    await svc.approve(c.id, "bea")
    rows = causes()[3:]
    assert [(k, x) for k, _, x in rows[:2]] == [("requested", None), ("approved", None)]
    second, started = rows[2], rows[3]
    assert second[0] == "approved" and started[0] == "started" and started[2] == second[1]

    # a blocked request: blocked names requested, written in the same step
    await svc.request("ent_VALVE", "valve.open", requested_by="adam")
    blocked_req, blocked = causes()[-2:]
    assert blocked[0] == "blocked" and blocked[2] == blocked_req[1]


async def test_commands_follow_the_correlation_rule(svc: HelmService) -> None:
    # caused by a case: every command event carries the case's correlation
    c = await svc.request("ent_PORCH", "light.turn_on", requested_by="dispatch", case_id="case_1", correlation="corr_A")
    # caused by nothing: the requested event starts the chain, and the rest carry its id
    d = await svc.request("ent_PORCH", "light.turn_off", requested_by="adam")
    await svc.outbox.flush()
    pub = svc.bus.published  # type: ignore[attr-defined]
    assert [e.correlation for e in pub[:3]] == ["corr_A"] * 3
    first, *rest = pub[3:]
    assert d.correlation == first.id and first.kind == "control.command.requested"
    assert [e.correlation for e in rest] == [first.id] * 2 and c.correlation == "corr_A"


async def test_asking_again_with_a_key_makes_no_second_command(svc: HelmService) -> None:
    """Whoever lost the answer has to ask again, and mustn't switch something twice (areed145/relay#225)."""
    asked: dict[str, Any] = {"params": {"brightness_pct": 40}, "requested_by": "service:dispatch", "key": "task_1"}
    first, second = await asyncio.gather(*(svc.request("ent_PORCH", "light.turn_on", **asked) for _ in range(2)))
    again = await svc.request("ent_PORCH", "light.turn_on", **asked)
    assert first.id == second.id == again.id and again.state is CommandState.SUCCEEDED and len(calls(svc)) == 1
    with pytest.raises(CommandError, match="used for another command, light.turn_on on ent_PORCH"):
        await svc.request("ent_PORCH", "light.turn_off", requested_by="service:dispatch", key="task_1")
    other = await svc.request("ent_PORCH", "light.turn_on", **asked | {"requested_by": "seer"})  # a key is its asker's own
    assert other.id != first.id
    assert first.key == "task_1"
    assert {c.id for c in svc.commands(key="task_1")} == {first.id, other.id} and svc.commands(key="task_9") == []


async def test_a_blocked_command_isnt_tried_again_under_its_key(svc: HelmService) -> None:
    c = await svc.request("ent_PORCH", "valve.open", requested_by="service:dispatch", key="task_2")
    assert c.state is CommandState.BLOCKED
    assert (await svc.request("ent_PORCH", "valve.open", requested_by="service:dispatch", key="task_2")).id == c.id


async def test_the_hourly_limit_counts_from_when_a_command_ran(monkeypatch: pytest.MonkeyPatch) -> None:
    policy = {"name": "starts", "match": {"action": "pump.*"}, "approvals": 1, "approvers": ["owners"], "max_per_hour": 1}
    svc = HelmService(config(policies=[policy]), Database("memory"), MemoryBus("helm", "lake"))
    asked, owners = now(), {"roles": ["owners"]}
    first = await svc.request("ent_01J8ZPUMP", "pump.start", requested_by="cal")
    monkeypatch.setattr("helm.service.now", lambda: asked + timedelta(minutes=50))
    monkeypatch.setattr("helm.audit.now", lambda: asked + timedelta(minutes=50))
    assert (await svc.approve(first.id, "adam", **owners)).state is CommandState.SUCCEEDED
    monkeypatch.setattr("helm.service.now", lambda: asked + timedelta(minutes=65))
    second = await svc.request("ent_01J8ZPUMP", "pump.start", requested_by="cal")
    assert second.state is CommandState.BLOCKED and "per hour" in second.reasons[0]
    monkeypatch.setattr("helm.service.now", lambda: asked + timedelta(minutes=111))
    third = await svc.request("ent_01J8ZPUMP", "pump.start", requested_by="cal")
    assert third.state is CommandState.PENDING
