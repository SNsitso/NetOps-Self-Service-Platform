"""NetworkChangeWorkflow: plan, wait for a human decision, apply, verify. See docs/workflows.md.

Workflow code must be deterministic: no I/O, no system clock, no randomness. Everything
that touches the outside world is an activity; time comes from `workflow.now()`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from netops.workflows.activities import ChangeActivities

TASK_QUEUE = "network-changes"
DEFAULT_APPROVAL_TIMEOUT = timedelta(hours=72)


def workflow_id(change_request_id: str) -> str:
    """One workflow per change request: starting it twice is impossible."""
    return f"change-request-{change_request_id}"


@dataclass(frozen=True)
class NetworkChangeInput:
    change_request_id: str
    approval_timeout_seconds: int = int(DEFAULT_APPROVAL_TIMEOUT.total_seconds())


@dataclass(frozen=True)
class Progress:
    stage: str
    approval_deadline: str | None  # ISO 8601, UTC


class Stage(StrEnum):
    PLANNING = "planning"
    AWAITING_DECISION = "awaiting_decision"
    APPLYING = "applying"
    VERIFYING = "verifying"
    DONE = "done"


DATABASE_STEP = timedelta(seconds=30)
TERRAFORM_STEP = timedelta(minutes=15)


@workflow.defn
class NetworkChangeWorkflow:
    def __init__(self) -> None:
        self._stage = Stage.PLANNING
        self._decision_recorded = False
        self._deadline: str | None = None

    @workflow.run
    async def run(self, change: NetworkChangeInput) -> str:
        cr_id = change.change_request_id

        await workflow.execute_activity_method(
            ChangeActivities.plan_change, cr_id, start_to_close_timeout=TERRAFORM_STEP
        )

        decision = await self._wait_for_decision(
            cr_id, timedelta(seconds=change.approval_timeout_seconds)
        )
        if decision != "approved":
            return self._finish(decision)

        self._stage = Stage.APPLYING
        await workflow.execute_activity_method(
            ChangeActivities.apply_change, cr_id, start_to_close_timeout=TERRAFORM_STEP
        )

        self._stage = Stage.VERIFYING
        healthy = await workflow.execute_activity_method(
            ChangeActivities.verify_change, cr_id, start_to_close_timeout=TERRAFORM_STEP
        )
        if not healthy:
            return self._finish("verifying")  # rollback (Saga) comes with the error handling

        await workflow.execute_activity_method(
            ChangeActivities.complete_change, cr_id, start_to_close_timeout=DATABASE_STEP
        )
        return self._finish("completed")

    async def _wait_for_decision(self, cr_id: str, timeout: timedelta) -> str:
        """Wait for a decision until the deadline; the database has the last word (ADR-0006)."""
        self._stage = Stage.AWAITING_DECISION
        deadline = workflow.now() + timeout
        self._deadline = deadline.isoformat()
        decision = "planned"
        while decision == "planned":
            remaining = deadline - workflow.now()
            try:
                # The deadline is fixed: a spurious signal does not restart the countdown.
                await workflow.wait_condition(
                    lambda: self._decision_recorded, timeout=max(remaining, timedelta(0))
                )
            except TimeoutError:
                return await workflow.execute_activity_method(
                    ChangeActivities.expire_if_undecided,
                    cr_id,
                    start_to_close_timeout=DATABASE_STEP,
                )
            self._decision_recorded = False
            decision = await workflow.execute_activity_method(
                ChangeActivities.resolve_decision, cr_id, start_to_close_timeout=DATABASE_STEP
            )
        return decision

    @workflow.signal
    def decision_recorded(self) -> None:
        """An approver decided (ADR-0006): wake up and read the decision from the database."""
        self._decision_recorded = True

    @workflow.query
    def progress(self) -> Progress:
        return Progress(stage=self._stage.value, approval_deadline=self._deadline)

    def _finish(self, status: str) -> str:
        self._stage = Stage.DONE
        return status
