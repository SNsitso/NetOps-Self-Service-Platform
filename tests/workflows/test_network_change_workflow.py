"""NetworkChangeWorkflow on Temporal's test server, with scripted stand-in activities."""

import uuid
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import pytest
from temporalio import activity
from temporalio.client import WorkflowHandle
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from netops.workflows.activities import RefusalRequest, RollbackRequest
from netops.workflows.network_change import (
    TASK_QUEUE,
    NetworkChangeInput,
    NetworkChangeWorkflow,
    workflow_id,
)

# The test server (conftest.py) lives for the whole session, so does the event loop.
pytestmark = pytest.mark.asyncio(loop_scope="session")

Behaviour = Callable[[int], Any]  # receives the attempt number; raise to fail


def fails(message: str, *, retryable: bool = True, times: int = 1000) -> Behaviour:
    def behaviour(attempt: int) -> None:
        if attempt <= times:
            raise ApplicationError(message, type="ScriptedFailure", non_retryable=not retryable)

    return behaviour


class FakeActivities:
    """Stand-ins with the real activity names; each can be scripted to fail."""

    def __init__(self, decisions: list[str], at_deadline: str = "expired", **behaviours: Behaviour):
        self.calls: list[str] = []
        self.attempts: Counter[str] = Counter()
        self.decisions = decisions
        self.at_deadline = at_deadline
        self.behaviours = behaviours
        self.expired_at: datetime | None = None
        self.rollback_reason: str | None = None
        self.refusal_reason: str | None = None
        self.applied = True

    def _run(self, name: str) -> None:
        self.calls.append(name)
        self.attempts[name] += 1
        if name in self.behaviours:
            self.behaviours[name](self.attempts[name])

    def all(self) -> list[Callable[..., Any]]:
        @activity.defn(name="plan_change")
        async def plan_change(cr_id: str) -> str:
            self._run("plan")
            return "Plan: 1 to add, 0 to change, 0 to destroy."

        @activity.defn(name="resolve_decision")
        async def resolve_decision(cr_id: str) -> str:
            self._run("resolve")
            return self.decisions.pop(0)

        @activity.defn(name="expire_if_undecided")
        async def expire_if_undecided(cr_id: str) -> str:
            self._run("expire")
            # Server time when the timer fired. (Reading the clock after `result()` is not
            # reliable: with nothing left to wait for, the test server jumps far ahead.)
            self.expired_at = activity.info().current_attempt_scheduled_time
            return self.at_deadline

        @activity.defn(name="apply_change")
        async def apply_change(cr_id: str) -> bool:
            self._run("apply")
            return self.applied

        @activity.defn(name="verify_change")
        async def verify_change(cr_id: str) -> None:
            self._run("verify")

        @activity.defn(name="complete_change")
        async def complete_change(cr_id: str) -> None:
            self._run("complete")

        @activity.defn(name="record_in_inventory")
        async def record_in_inventory(cr_id: str) -> None:
            self._run("inventory")

        @activity.defn(name="rollback_change")
        async def rollback_change(request: RollbackRequest) -> None:
            self.rollback_reason = request.reason
            self._run("rollback")

        @activity.defn(name="mark_rollback_failed")
        async def mark_rollback_failed(request: RollbackRequest) -> None:
            self._run("rollback_failed")

        @activity.defn(name="refuse_change")
        async def refuse_change(request: RefusalRequest) -> None:
            self.refusal_reason = request.reason
            self._run("refuse")

        @activity.defn(name="notify_requester")
        async def notify_requester(cr_id: str) -> None:
            self._run("notify")

        return [
            plan_change,
            resolve_decision,
            expire_if_undecided,
            apply_change,
            verify_change,
            complete_change,
            record_in_inventory,
            rollback_change,
            mark_rollback_failed,
            refuse_change,
            notify_requester,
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


async def run_approved(env: WorkflowEnvironment, fake: FakeActivities) -> str:
    worker, handle = await start(env, fake)
    async with worker:
        await wait_for_stage(handle, "awaiting_decision")
        await handle.signal(NetworkChangeWorkflow.decision_recorded)
        return await handle.result()


class TestHappyPath:
    async def test_an_approved_change_is_applied_verified_and_completed(
        self, env: WorkflowEnvironment
    ) -> None:
        fake = FakeActivities(decisions=["approved"])
        worker, handle = await start(env, fake)
        async with worker:
            await wait_for_stage(handle, "awaiting_decision")
            assert fake.calls == ["plan"]

            await handle.signal(NetworkChangeWorkflow.decision_recorded)

            assert await handle.result() == "completed"
            assert fake.calls == [
                "plan",
                "resolve",
                "apply",
                "verify",
                "complete",
                "inventory",
                "notify",
            ]
            assert (await handle.query(NetworkChangeWorkflow.progress)).stage == "done"

    async def test_a_second_workflow_for_the_same_change_is_refused(
        self, env: WorkflowEnvironment
    ) -> None:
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


class TestPlanRefused:
    async def test_a_change_the_network_refuses_to_plan_is_rejected(
        self, env: WorkflowEnvironment
    ) -> None:
        fake = FakeActivities(
            decisions=[],
            plan=fails(
                "security group 'billing-old' is not managed by the platform", retryable=False
            ),
        )
        worker, handle = await start(env, fake)
        async with worker:
            assert await handle.result() == "rejected"
        assert fake.calls == ["plan", "refuse", "notify"]
        assert fake.refusal_reason == (
            "This change cannot be planned: "
            "security group 'billing-old' is not managed by the platform"
        )

    async def test_a_plan_that_keeps_failing_is_rejected_after_its_retries(
        self, env: WorkflowEnvironment
    ) -> None:
        fake = FakeActivities(decisions=[], plan=fails("RequestLimitExceeded: throttled"))
        worker, handle = await start(env, fake)
        async with worker:
            assert await handle.result() == "rejected"
        assert fake.attempts["plan"] == 5
        assert fake.calls[-2:] == ["refuse", "notify"]


class TestDecision:
    @pytest.mark.parametrize("decision", ["rejected", "cancelled"])
    async def test_a_refused_change_never_touches_the_network(
        self, env: WorkflowEnvironment, decision: str
    ) -> None:
        fake = FakeActivities(decisions=[decision])
        assert await run_approved(env, fake) == decision
        assert fake.calls == ["plan", "resolve", "notify"]

    async def test_an_early_or_duplicate_signal_does_not_end_the_wait(
        self, env: WorkflowEnvironment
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


class TestApprovalDeadline:
    async def test_nobody_decides_in_time_and_the_change_expires(
        self, env: WorkflowEnvironment
    ) -> None:
        fake = FakeActivities(decisions=[])
        worker, handle = await start(env, fake)
        async with worker:
            await wait_for_stage(handle, "awaiting_decision")
            progress = await handle.query(NetworkChangeWorkflow.progress)

            assert await handle.result() == "expired"  # the test server skips the 72 hours

            assert fake.calls == ["plan", "expire", "notify"]
            assert progress.approval_deadline is not None
            assert fake.expired_at is not None
            assert fake.expired_at >= datetime.fromisoformat(progress.approval_deadline)

    async def test_an_approval_that_wins_the_race_with_the_deadline_stands(
        self, env: WorkflowEnvironment
    ) -> None:
        """Approved in the database just before the timer fired, signal not yet delivered."""
        fake = FakeActivities(decisions=[], at_deadline="approved")
        worker, handle = await start(env, fake, approval_timeout=timedelta(minutes=5))
        async with worker:
            assert await handle.result() == "completed"
            assert fake.calls == [
                "plan",
                "expire",
                "apply",
                "verify",
                "complete",
                "inventory",
                "notify",
            ]

    async def test_a_spurious_signal_does_not_restart_the_countdown(
        self, env: WorkflowEnvironment
    ) -> None:
        fake = FakeActivities(decisions=["planned"])
        worker, handle = await start(env, fake, approval_timeout=timedelta(hours=1))
        async with worker:
            await wait_for_stage(handle, "awaiting_decision")
            started = await env.get_current_time()
            await env.sleep(timedelta(minutes=50))
            await handle.signal(NetworkChangeWorkflow.decision_recorded)

            assert await handle.result() == "expired"
            assert fake.calls == ["plan", "resolve", "expire", "notify"]
            # Expired one hour after planning, not one hour after the signal (that would be 1h50).
            assert fake.expired_at is not None
            assert fake.expired_at - started < timedelta(minutes=61)


class TestFailuresAndCompensation:
    async def test_a_transient_apply_failure_is_retried(self, env: WorkflowEnvironment) -> None:
        fake = FakeActivities(decisions=["approved"], apply=fails("throttled", times=2))

        assert await run_approved(env, fake) == "completed"
        assert fake.attempts["apply"] == 3
        assert "rollback" not in fake.calls

    async def test_an_apply_that_keeps_failing_is_rolled_back(
        self, env: WorkflowEnvironment
    ) -> None:
        fake = FakeActivities(decisions=["approved"], apply=fails("throttled"))

        assert await run_approved(env, fake) == "rolled_back"
        assert fake.attempts["apply"] == 3  # APPLY_RETRY.maximum_attempts
        assert fake.calls[-2:] == ["rollback", "notify"]
        assert fake.rollback_reason == "applying failed: throttled"

    async def test_a_permanent_apply_failure_is_not_retried(self, env: WorkflowEnvironment) -> None:
        fake = FakeActivities(
            decisions=["approved"], apply=fails("permission denied", retryable=False)
        )

        assert await run_approved(env, fake) == "rolled_back"
        assert fake.attempts["apply"] == 1

    async def test_a_failed_verification_is_rolled_back(self, env: WorkflowEnvironment) -> None:
        fake = FakeActivities(decisions=["approved"], verify=fails("DNS does not resolve"))

        assert await run_approved(env, fake) == "rolled_back"
        assert fake.attempts["verify"] == 3  # flaky checks get a second chance
        assert "complete" not in fake.calls
        assert fake.rollback_reason == "verifying failed: DNS does not resolve"

    async def test_a_flaky_verification_that_recovers_completes(
        self, env: WorkflowEnvironment
    ) -> None:
        fake = FakeActivities(decisions=["approved"], verify=fails("not yet", times=1))

        assert await run_approved(env, fake) == "completed"

    async def test_a_failed_rollback_is_recorded_for_a_human(
        self, env: WorkflowEnvironment
    ) -> None:
        fake = FakeActivities(
            decisions=["approved"],
            verify=fails("unreachable"),
            rollback=fails("state lock held", retryable=False),
        )

        assert await run_approved(env, fake) == "rollback_failed"
        assert fake.calls[-3:] == ["rollback", "rollback_failed", "notify"]

    async def test_a_failed_notification_never_fails_the_change(
        self, env: WorkflowEnvironment
    ) -> None:
        fake = FakeActivities(decisions=["approved"], notify=fails("smtp down"))

        assert await run_approved(env, fake) == "completed"
        assert fake.attempts["notify"] == 3


async def test_a_change_cancelled_after_approval_is_not_applied(env: WorkflowEnvironment) -> None:
    fake = FakeActivities(decisions=["approved"])
    fake.applied = False  # the apply step found the change cancelled

    assert await run_approved(env, fake) == "cancelled"
    assert "verify" not in fake.calls and "rollback" not in fake.calls


class TestInventory:
    async def test_netbox_refusing_the_update_never_undoes_a_live_change(
        self, env: WorkflowEnvironment
    ) -> None:
        fake = FakeActivities(
            decisions=["approved"],
            inventory=fails("NetBox rejected the address", retryable=False),
        )
        assert await run_approved(env, fake) == "completed"
        assert "rollback" not in fake.calls
        assert fake.calls[-2:] == ["inventory", "notify"]

    async def test_netbox_down_for_a_while_is_retried(self, env: WorkflowEnvironment) -> None:
        fake = FakeActivities(decisions=["approved"], inventory=fails("NetBox timed out", times=3))
        assert await run_approved(env, fake) == "completed"
        assert fake.attempts["inventory"] == 4
