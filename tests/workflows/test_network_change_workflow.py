"""NetworkChangeWorkflow on Temporal's test server, with stand-in activities."""

import uuid
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from temporalio import activity
from temporalio.client import WorkflowHandle
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from netops.workflows.network_change import (
    NetworkChangeInput,
    NetworkChangeWorkflow,
    workflow_id,
)

TASK_QUEUE = "test-network-changes"

# The test server (conftest.py) lives for the whole session, so does the event loop.
pytestmark = pytest.mark.asyncio(loop_scope="session")


class FakeActivities:
    """Records calls and returns scripted answers, under the real activity names."""

    def __init__(
        self, decisions: list[str], healthy: bool = True, at_deadline: str = "expired"
    ) -> None:
        self.calls: list[str] = []
        self.decisions = decisions
        self.healthy = healthy
        self.at_deadline = at_deadline
        self.expired_at: datetime | None = None

    def all(self) -> list[Callable[..., Any]]:
        @activity.defn(name="plan_change")
        async def plan_change(cr_id: str) -> str:
            self.calls.append("plan")
            return "Plan: 1 to add, 0 to change, 0 to destroy."

        @activity.defn(name="resolve_decision")
        async def resolve_decision(cr_id: str) -> str:
            self.calls.append("resolve")
            return self.decisions.pop(0)

        @activity.defn(name="expire_if_undecided")
        async def expire_if_undecided(cr_id: str) -> str:
            self.calls.append("expire")
            # Server time when the timer fired. (Reading the clock after `result()` is not
            # reliable: with nothing left to wait for, the test server jumps far ahead.)
            self.expired_at = activity.info().current_attempt_scheduled_time
            return self.at_deadline

        @activity.defn(name="apply_change")
        async def apply_change(cr_id: str) -> None:
            self.calls.append("apply")

        @activity.defn(name="verify_change")
        async def verify_change(cr_id: str) -> bool:
            self.calls.append("verify")
            return self.healthy

        @activity.defn(name="complete_change")
        async def complete_change(cr_id: str) -> None:
            self.calls.append("complete")

        return [
            plan_change,
            resolve_decision,
            expire_if_undecided,
            apply_change,
            verify_change,
            complete_change,
        ]


async def start(
    env: WorkflowEnvironment,
    fake: FakeActivities,
    approval_timeout: timedelta = timedelta(hours=72),
) -> tuple[Worker, WorkflowHandle[Any, str]]:
    task_queue = f"{TASK_QUEUE}-{uuid.uuid4()}"  # one queue per test: workers never collide
    worker = Worker(
        env.client, task_queue=task_queue, workflows=[NetworkChangeWorkflow], activities=fake.all()
    )
    cr_id = str(uuid.uuid4())
    handle = await env.client.start_workflow(
        NetworkChangeWorkflow.run,
        NetworkChangeInput(cr_id, int(approval_timeout.total_seconds())),
        id=workflow_id(cr_id),
        task_queue=task_queue,
    )
    return worker, handle


async def wait_for_stage(handle: WorkflowHandle[Any, str], stage: str) -> None:
    for _ in range(100):
        if (await handle.query(NetworkChangeWorkflow.progress)).stage == stage:
            return
    raise AssertionError(f"workflow never reached {stage}")


async def test_an_approved_change_is_applied_verified_and_completed(
    env: WorkflowEnvironment,
) -> None:
    fake = FakeActivities(decisions=["approved"])
    worker, handle = await start(env, fake)
    async with worker:
        await wait_for_stage(handle, "awaiting_decision")
        assert fake.calls == ["plan"]

        await handle.signal(NetworkChangeWorkflow.decision_recorded)

        assert await handle.result() == "completed"
        assert fake.calls == ["plan", "resolve", "apply", "verify", "complete"]
        assert (await handle.query(NetworkChangeWorkflow.progress)).stage == "done"


@pytest.mark.parametrize("decision", ["rejected", "cancelled"])
async def test_a_refused_change_never_touches_the_network(
    env: WorkflowEnvironment, decision: str
) -> None:
    fake = FakeActivities(decisions=[decision])
    worker, handle = await start(env, fake)
    async with worker:
        await wait_for_stage(handle, "awaiting_decision")
        await handle.signal(NetworkChangeWorkflow.decision_recorded)

        assert await handle.result() == decision
        assert fake.calls == ["plan", "resolve"]


async def test_an_early_or_duplicate_signal_does_not_end_the_wait(
    env: WorkflowEnvironment,
) -> None:
    """ADR-0006: the signal is a wake-up call; the database still says 'planned'."""
    fake = FakeActivities(decisions=["planned", "approved"])
    worker, handle = await start(env, fake)
    async with worker:
        await wait_for_stage(handle, "awaiting_decision")
        await handle.signal(NetworkChangeWorkflow.decision_recorded)
        await wait_for_stage(handle, "awaiting_decision")
        await handle.signal(NetworkChangeWorkflow.decision_recorded)

        assert await handle.result() == "completed"
        assert fake.calls.count("resolve") == 2


async def test_a_second_workflow_for_the_same_change_is_refused(
    env: WorkflowEnvironment,
) -> None:
    from temporalio.exceptions import WorkflowAlreadyStartedError

    fake = FakeActivities(decisions=["rejected"])
    worker, handle = await start(env, fake)
    async with worker:
        with pytest.raises(WorkflowAlreadyStartedError):
            await env.client.start_workflow(
                NetworkChangeWorkflow.run,
                NetworkChangeInput(handle.id.removeprefix("change-request-")),
                id=handle.id,
                task_queue="any-queue",
            )
        await handle.signal(NetworkChangeWorkflow.decision_recorded)
        await handle.result()


async def test_nobody_decides_in_time_and_the_change_expires(env: WorkflowEnvironment) -> None:
    fake = FakeActivities(decisions=[])
    worker, handle = await start(env, fake)
    async with worker:
        await wait_for_stage(handle, "awaiting_decision")
        progress = await handle.query(NetworkChangeWorkflow.progress)

        assert await handle.result() == "expired"  # the test server skips the 72 hours

        assert fake.calls == ["plan", "expire"]
        assert progress.approval_deadline is not None
        assert fake.expired_at is not None
        assert fake.expired_at >= datetime.fromisoformat(progress.approval_deadline)


async def test_an_approval_that_wins_the_race_with_the_deadline_stands(
    env: WorkflowEnvironment,
) -> None:
    """Approved in the database just before the timer fired, signal not yet delivered."""
    fake = FakeActivities(decisions=[], at_deadline="approved")
    worker, handle = await start(env, fake, approval_timeout=timedelta(minutes=5))
    async with worker:
        assert await handle.result() == "completed"
        assert fake.calls == ["plan", "expire", "apply", "verify", "complete"]


async def test_a_spurious_signal_does_not_restart_the_countdown(env: WorkflowEnvironment) -> None:
    fake = FakeActivities(decisions=["planned"])
    worker, handle = await start(env, fake, approval_timeout=timedelta(hours=1))
    async with worker:
        await wait_for_stage(handle, "awaiting_decision")
        started = await env.get_current_time()
        await env.sleep(timedelta(minutes=50))
        await handle.signal(NetworkChangeWorkflow.decision_recorded)

        assert await handle.result() == "expired"
        assert fake.calls == ["plan", "resolve", "expire"]
        # Expired one hour after planning, not one hour after the signal (that would be 1h50).
        assert fake.expired_at is not None
        assert fake.expired_at - started < timedelta(minutes=61)
