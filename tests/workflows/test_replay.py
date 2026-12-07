"""Determinism: recorded histories must replay with the current workflow code.

Workflows can run for days. When a new version of the worker is deployed, the workflows
already running are replayed with the new code; if it takes a different path, they fail
with a non-determinism error. Replaying recorded histories in CI catches that before
deployment. Changing the workflow on purpose needs `workflow.patched()` and new recordings.

Recordings are made by running this file with NETOPS_RECORD_HISTORIES=1.
"""

import os
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from temporalio import workflow
from temporalio.client import WorkflowHistory
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker
from temporalio.workflow import NondeterminismError

from netops.workflows.network_change import (
    NetworkChangeInput,
    NetworkChangeWorkflow,
    workflow_id,
)
from tests.workflows.test_network_change_workflow import (
    FakeActivities,
    fails,
    start,
    wait_for_stage,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

HISTORIES = Path(__file__).parent / "histories"
RECORD = os.environ.get("NETOPS_RECORD_HISTORIES") == "1"
# Bump when the workflow changes on purpose (with workflow.patched), then record:
# older recordings stay, because workflows started with older code may still be running.
VERSION = "v3"


async def record_completed(env: WorkflowEnvironment) -> WorkflowHistory:
    fake = FakeActivities(decisions=["approved"])
    worker, handle = await start(env, fake)
    async with worker:
        await wait_for_stage(handle, "awaiting_decision")
        await handle.signal(NetworkChangeWorkflow.decision_recorded)
        await handle.result()
    return await handle.fetch_history()


async def record_rolled_back(env: WorkflowEnvironment) -> WorkflowHistory:
    fake = FakeActivities(decisions=["approved"], verify=fails("unreachable"))
    worker, handle = await start(env, fake)
    async with worker:
        await wait_for_stage(handle, "awaiting_decision")
        await handle.signal(NetworkChangeWorkflow.decision_recorded)
        await handle.result()
    return await handle.fetch_history()


async def record_expired(env: WorkflowEnvironment) -> WorkflowHistory:
    fake = FakeActivities(decisions=[])
    worker, handle = await start(env, fake, approval_timeout=timedelta(hours=1))
    async with worker:
        await handle.result()
    return await handle.fetch_history()


RECORDERS = {
    "completed": record_completed,
    "rolled_back": record_rolled_back,
    "expired": record_expired,
}


@pytest.mark.skipif(not RECORD, reason="set NETOPS_RECORD_HISTORIES=1 to record histories")
@pytest.mark.parametrize("name", sorted(RECORDERS))
async def test_record_history(env: WorkflowEnvironment, name: str) -> None:
    history = await RECORDERS[name](env)
    (HISTORIES / f"{name}-{VERSION}.json").write_text(history.to_json() + "\n")


def load(path: Path) -> WorkflowHistory:
    return WorkflowHistory.from_json(f"recorded-{path.stem}", path.read_text())


RECORDINGS = sorted(HISTORIES.glob("*.json"))


@pytest.mark.parametrize("path", RECORDINGS, ids=[p.stem for p in RECORDINGS])
async def test_recorded_histories_replay_with_the_current_code(path: Path) -> None:
    replayer = Replayer(workflows=[NetworkChangeWorkflow])
    await replayer.replay_workflow(load(path))


@workflow.defn(name="NetworkChangeWorkflow")
class ReorderedWorkflow:
    """A careless change: verify before apply. Running workflows must not accept it."""

    @workflow.run
    async def run(self, change: NetworkChangeInput) -> str:
        await workflow.execute_activity(
            "verify_change", change.change_request_id, start_to_close_timeout=timedelta(minutes=1)
        )
        return "completed"


async def test_an_incompatible_change_is_caught_by_the_replay() -> None:
    replayer = Replayer(workflows=[ReorderedWorkflow])
    with pytest.raises(NondeterminismError):
        await replayer.replay_workflow(load(HISTORIES / "completed-v1.json"))


async def test_a_workflow_survives_the_loss_of_its_worker(env: WorkflowEnvironment) -> None:
    """The first worker dies while waiting for approval; a new one finishes the job."""
    fake = FakeActivities(decisions=["approved"])
    task_queue = f"durability-{uuid.uuid4()}"
    # No workflow cache: the next workflow task goes to the shared task queue instead of
    # this worker's "sticky" queue (a real server falls back after a few seconds; the test
    # server does not). It also forces the new worker to rebuild the state by replay.
    first_worker = Worker(
        env.client,
        task_queue=task_queue,
        workflows=[NetworkChangeWorkflow],
        activities=fake.all(),
        max_cached_workflows=0,
    )
    cr_id = str(uuid.uuid4())
    handle = await env.client.start_workflow(
        NetworkChangeWorkflow.run,
        NetworkChangeInput(cr_id),
        id=workflow_id(cr_id),
        task_queue=task_queue,
    )
    async with first_worker:
        await wait_for_stage(handle, "awaiting_decision")
    # first_worker is gone: nothing is running the workflow any more

    async with Worker(
        env.client, task_queue=task_queue, workflows=[NetworkChangeWorkflow], activities=fake.all()
    ):
        await handle.signal(NetworkChangeWorkflow.decision_recorded)
        assert await handle.result() == "completed"

    assert fake.calls.count("plan") == 1  # replayed from history, not planned again
