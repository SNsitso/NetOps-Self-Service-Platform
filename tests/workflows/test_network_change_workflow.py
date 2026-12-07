"""NetworkChangeWorkflow on Temporal's test server, with stand-in activities."""

import uuid
from collections.abc import Callable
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

    def __init__(self, decisions: list[str], healthy: bool = True) -> None:
        self.calls: list[str] = []
        self.decisions = decisions
        self.healthy = healthy

    def all(self) -> list[Callable[..., Any]]:
        @activity.defn(name="plan_change")
        async def plan_change(cr_id: str) -> str:
            self.calls.append("plan")
            return "Plan: 1 to add, 0 to change, 0 to destroy."

        @activity.defn(name="resolve_decision")
        async def resolve_decision(cr_id: str) -> str:
            self.calls.append("resolve")
            return self.decisions.pop(0)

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

        return [plan_change, resolve_decision, apply_change, verify_change, complete_change]


async def start(
    env: WorkflowEnvironment, fake: FakeActivities
) -> tuple[Worker, WorkflowHandle[Any, str]]:
    worker = Worker(
        env.client, task_queue=TASK_QUEUE, workflows=[NetworkChangeWorkflow], activities=fake.all()
    )
    cr_id = str(uuid.uuid4())
    handle = await env.client.start_workflow(
        NetworkChangeWorkflow.run,
        NetworkChangeInput(cr_id),
        id=workflow_id(cr_id),
        task_queue=TASK_QUEUE,
    )
    return worker, handle


async def wait_for_stage(handle: WorkflowHandle[Any, str], stage: str) -> None:
    for _ in range(100):
        if await handle.query(NetworkChangeWorkflow.progress) == stage:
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
        assert await handle.query(NetworkChangeWorkflow.progress) == "done"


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
                task_queue=TASK_QUEUE,
            )
        await handle.signal(NetworkChangeWorkflow.decision_recorded)
        await handle.result()
