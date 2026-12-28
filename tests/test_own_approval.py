"""The requester's own approval, on the targets a policy lists (#37)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from helm.bus import MemoryBus
from helm.db import Database
from helm.models import CommandState
from helm.policy import Policy
from helm.service import CommandError, HelmService

from .conftest import calls, config

LIGHTS: dict[str, Any] = {"name": "lights", "match": {"action": "light.*"}, "approvals": 1, "approvers": ["owners"],
                          "own_approval": ["ent_PORCH"]}


def helm(**kw: Any) -> HelmService:
    return HelmService(config(policies=[LIGHTS | kw]), Database("memory"), MemoryBus("helm", "lake"))


async def test_a_persons_own_approval_is_enough_on_a_listed_device_and_is_on_the_record() -> None:
    svc = helm()
    c = await svc.request("ent_PORCH", "light.turn_on", requested_by="adam")
    assert c.own_approval and c.state is CommandState.PENDING and calls(svc) == []  # asking isn't approving
    c = await svc.approve(c.id, "adam")
    assert c.state is CommandState.SUCCEEDED and [a.by for a in c.approvals] == ["adam"]
    assert "approved" in [e["event"] for e in svc.audit.entries(c.id)]


async def test_every_other_device_and_everyone_without_the_role_still_waits() -> None:
    svc = helm()
    hall = await svc.request("ent_HALL", "light.turn_on", requested_by="adam")
    with pytest.raises(CommandError, match="own command"):
        await svc.approve(hall.id, "adam")
    cals = await svc.request("ent_PORCH", "light.turn_on", requested_by="cal")
    with pytest.raises(CommandError, match="needs one of the roles"):
        await svc.approve(cals.id, "cal")
    assert calls(svc) == []


@pytest.mark.parametrize("who", ["agent:seer", "service:dispatch"])
async def test_an_agent_or_a_workflow_still_waits_for_a_person(who: str) -> None:
    svc = HelmService(config(policies=[LIGHTS], roles={who: ["owners"], "adam": ["owners"]}), Database("memory"),
                      MemoryBus("helm", "lake"))
    c = await svc.request("ent_PORCH", "light.turn_on", requested_by=who)
    with pytest.raises(CommandError, match="only a person can approve"):
        await svc.approve(c.id, who)
    assert calls(svc) == []
    if who.startswith("service:"):  # nor does handing it to a person make it theirs to approve
        await svc.reassign(c.id, "adam", by=who)
        with pytest.raises(CommandError, match="handed to them"):
            await svc.approve(c.id, "adam")


async def test_with_two_approvals_someone_else_is_still_needed() -> None:
    svc = helm(approvals=2)
    c = await svc.request("ent_PORCH", "light.turn_on", requested_by="adam")
    assert (await svc.approve(c.id, "adam")).state is CommandState.PENDING
    with pytest.raises(CommandError, match="already approved"):
        await svc.approve(c.id, "adam")
    assert (await svc.approve(c.id, "bea")).state is CommandState.SUCCEEDED


async def test_a_persons_own_approval_does_not_overrule_someone_elses_hold() -> None:
    svc = helm()
    c = await svc.request("ent_PORCH", "light.turn_on", requested_by="adam")
    hold = await svc.hold("cal", command_id=c.id, reason="wet paint")
    with pytest.raises(CommandError, match="wet paint"):
        await svc.approve(c.id, "adam")
    with pytest.raises(CommandError, match="cal put your command on hold"):
        await svc.lift(hold.id, "adam", "it is dry")
    await svc.lift(hold.id, "bea", "it is dry")
    own = await svc.hold("adam", command_id=c.id)
    await svc.lift(own.id, "adam", "never mind")  # their own they can
    assert (await svc.approve(c.id, "adam")).state is CommandState.SUCCEEDED


async def test_a_command_keeps_the_rule_it_was_asked_for_under() -> None:
    svc = helm(own_approval=["ent_HALL"])
    c = await svc.request("ent_PORCH", "light.turn_on", requested_by="adam")
    svc.policies.policies[0].own_approval.append("ent_PORCH")
    with pytest.raises(CommandError, match="own command"):
        await svc.approve(c.id, "adam")


async def test_a_preview_says_whose_approval_counts() -> None:
    svc = helm()
    assert (await svc.preview("ent_PORCH", "light.turn_on", requested_by="adam"))["own_approval"] is True
    assert (await svc.preview("ent_HALL", "light.turn_on", requested_by="adam"))["own_approval"] is False


@pytest.mark.parametrize("bad", [{"approvers": []}, {"approvals": 0}, {"own_approval": ["*"]}, {"own_approval": ["ent_?"]}])
def test_devices_are_listed_one_by_one_for_named_roles(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="own_approval"):
        Policy.model_validate(LIGHTS | bad)


@pytest.mark.parametrize(("target", "own"), [("ent_PORCH", True), ("ent_HALL", False)])
async def test_whoever_pages_the_approver_can_tell_who_asked_and_whether_they_may(target: str, own: bool) -> None:
    svc = helm()
    c = await svc.request(target, "light.turn_on", requested_by="adam")
    [asked] = svc.db.query("SELECT data FROM helm_events WHERE kind = 'control.command.requested' AND ref = ?", (c.id,))
    said = json.loads(asked["data"])
    assert (said["requested_by"], said["own_approval"]) == ("adam", own)
