"""NetworkChangeWorkflow: plan, wait for a human decision, apply, verify. See docs/workflows.md.

Workflow code must be deterministic: no I/O, no system clock, no randomness. Everything
that touches the outside world is an activity.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    from netops.workflows.activities import ChangeActivities

TASK_QUEUE = "network-changes"


def workflow_id(change_request_id: str) -> str:
    """One workflow per change request: starting it twice is impossible."""
    return f"change-request-{change_request_id}"


@dataclass(frozen=True)
class NetworkChangeInput:
    change_request_id: str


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

    @workflow.run
    async def run(self, change: NetworkChangeInput) -> str:
        cr_id = change.change_request_id

        await workflow.execute_activity_method(
            ChangeActivities.plan_change, cr_id, start_to_close_timeout=TERRAFORM_STEP
        )

        self._stage = Stage.AWAITING_DECISION
        decision = "planned"
        while decision == "planned":  # a signal only wakes us up: the database decides
            await workflow.wait_condition(lambda: self._decision_recorded)
            self._decision_recorded = False
            decision = await workflow.execute_activity_method(
                ChangeActivities.resolve_decision, cr_id, start_to_close_timeout=DATABASE_STEP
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

    @workflow.signal
    def decision_recorded(self) -> None:
        """An approver decided (ADR-0006): wake up and read the decision from the database."""
        self._decision_recorded = True

    @workflow.query
    def progress(self) -> str:
        return self._stage.value

    def _finish(self, status: str) -> str:
        self._stage = Stage.DONE
        return status
