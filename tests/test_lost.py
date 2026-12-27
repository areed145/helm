"""A command whose Helm stopped while it was running (#72)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from helm import service
from helm.bus import MemoryBus
from helm.models import Command, CommandState
from helm.service import LOST, HelmService

from .conftest import config


class Slow:
    name = "slow"

    def __init__(self) -> None:
        self.begun, self.go_on, self.runs = asyncio.Event(), asyncio.Event(), 0

    async def dry_run(self, cmd: Command) -> dict[str, Any]:
        return {}

    async def execute(self, cmd: Command) -> dict[str, Any]:
        self.runs += 1
        self.begun.set()
        await self.go_on.wait()
        return {"done": True}


async def begin(svc: HelmService) -> tuple[Slow, asyncio.Task[Command]]:
    slow = svc.adapters["house"] = Slow()
    task = asyncio.create_task(svc.request("ent_PORCH", "light.turn_on", requested_by="cal"))
    await slow.begun.wait()
    return slow, task


def again(svc: HelmService) -> HelmService:
    """Another Helm on the same database."""
    return HelmService(config(), svc.db, MemoryBus("helm", "lake"))


async def test_a_command_whose_helm_stopped_fails_with_an_unknown_outcome(svc: HelmService) -> None:
    slow, task = await begin(svc)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    after = again(svc)
    [cmd] = after.commands()
    assert cmd.state is CommandState.RUNNING
    assert after.settle_lost(0) == [] and after.settle_lost(LOST - 1) == []
    assert after.settle_lost(LOST) == [cmd.id] and after.settle_lost(2 * LOST) == []
    cmd = after.get(cmd.id)
    assert cmd.state is CommandState.FAILED and "isn't known whether the equipment acted" in cmd.reasons[0]
    assert [e["event"] for e in after.audit.entries(cmd.id)] == ["requested", "started", "failed"]
    assert after.audit.verify()["ok"] and slow.runs == 1, "it isn't run again"
    await after.outbox.flush()
    assert isinstance(after.bus, MemoryBus)
    started, failed = after.bus.published[-2:]
    assert failed.kind == "control.command.failed" and failed.causation == started.id


async def test_one_that_another_helm_is_still_doing_is_left_alone(svc: HelmService, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "BEAT", 0.01)
    slow, task = await begin(svc)
    other = again(svc)
    for n in range(4):
        assert other.settle_lost(n * LOST) == [] and svc.settle_lost(n * LOST) == []
        await asyncio.sleep(0.05)
    slow.go_on.set()
    assert (await task).state is CommandState.SUCCEEDED
    assert other.settle_lost(9 * LOST) == [] and other.db.query("SELECT * FROM helm_running") == []


async def test_a_helm_that_was_only_held_up_has_the_last_word(svc: HelmService) -> None:
    slow, task = await begin(svc)
    other = again(svc)
    other.settle_lost(0)
    [lost] = other.settle_lost(LOST)
    slow.go_on.set()
    await task
    cmd = other.get(lost)
    assert cmd.state is CommandState.SUCCEEDED and cmd.reasons == []
    assert [e["event"] for e in svc.audit.entries(lost)] == ["requested", "started", "failed", "succeeded"]


async def test_one_left_running_by_an_older_helm_is_settled_too(svc: HelmService) -> None:
    _, task = await begin(svc)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    svc.db.execute("DELETE FROM helm_running")
    after = again(svc)
    after.settle_lost(0)
    assert len(after.settle_lost(LOST)) == 1
