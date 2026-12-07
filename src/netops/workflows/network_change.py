"""NetworkChangeWorkflow: plan, wait for a human decision, apply, verify. See docs/workflows.md.

Workflow code must be deterministic: no I/O, no system clock, no randomness. Everything
that touches the outside world is an activity; time comes from `workflow.now()`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, FailureError

with workflow.unsafe.imports_passed_through():
    from netops.application.orchestration import (
        DECISION_SIGNAL,
        PROGRESS_QUERY,
        WORKFLOW_TYPE,
    )
    from netops.application.orchestration import workflow_id as workflow_id
    from netops.workflows.activities import ChangeActivities, RefusalRequest, RollbackRequest

TASK_QUEUE = "network-changes"
DEFAULT_APPROVAL_TIMEOUT = timedelta(hours=72)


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
    ROLLING_BACK = "rolling_back"
    DONE = "done"


DATABASE_STEP = timedelta(seconds=30)
TERRAFORM_STEP = timedelta(minutes=15)

# Retry policies (docs/workflows.md). Non-retryable errors are flagged by the activities.
DATABASE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1), maximum_interval=timedelta(minutes=1)
)
PLAN_RETRY = RetryPolicy(initial_interval=timedelta(seconds=2), maximum_attempts=5)
APPLY_RETRY = RetryPolicy(initial_interval=timedelta(seconds=5), maximum_attempts=3)
VERIFY_RETRY = RetryPolicy(initial_interval=timedelta(seconds=10), maximum_attempts=3)
ROLLBACK_RETRY = RetryPolicy(initial_interval=timedelta(seconds=5), maximum_attempts=5)
NOTIFY_RETRY = RetryPolicy(initial_interval=timedelta(seconds=5), maximum_attempts=3)
# NetBox may be down for maintenance: keep trying for about a day before giving up.
INVENTORY_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=5),
    maximum_interval=timedelta(minutes=10),
    maximum_attempts=150,
)


@workflow.defn(name=WORKFLOW_TYPE)
class NetworkChangeWorkflow:
    def __init__(self) -> None:
        self._stage = Stage.PLANNING
        self._decision_recorded = False
        self._deadline: str | None = None

    @workflow.run
    async def run(self, change: NetworkChangeInput) -> str:
        cr_id = change.change_request_id

        try:
            await workflow.execute_activity_method(
                ChangeActivities.plan_change,
                cr_id,
                start_to_close_timeout=TERRAFORM_STEP,
                retry_policy=PLAN_RETRY,
            )
        except ActivityError as failure:
            # The inventory or the network refuses the change (unknown address, resource
            # already there, provider error after every retry): nothing was touched, the
            # platform rejects it and tells the requester.
            await workflow.execute_activity_method(
                ChangeActivities.refuse_change,
                RefusalRequest(cr_id, f"This change cannot be planned: {_cause(failure)}"),
                start_to_close_timeout=DATABASE_STEP,
                retry_policy=DATABASE_RETRY,
            )
            await self._notify(cr_id)
            self._stage = Stage.DONE
            return "rejected"

        decision = await self._wait_for_decision(
            cr_id, timedelta(seconds=change.approval_timeout_seconds)
        )
        if decision == "approved":
            decision = await self._carry_out(cr_id)
        await self._notify(cr_id)
        self._stage = Stage.DONE
        return decision

    async def _carry_out(self, cr_id: str) -> str:
        """Apply and verify; on failure, compensate with a rollback (Saga pattern)."""
        try:
            self._stage = Stage.APPLYING
            applied = await workflow.execute_activity_method(
                ChangeActivities.apply_change,
                cr_id,
                start_to_close_timeout=TERRAFORM_STEP,
                retry_policy=APPLY_RETRY,
            )
            # Added after the first release: workflows started before it recorded an
            # apply that returned nothing, and must replay the old path (docs/workflows.md).
            if workflow.patched("skip-apply-when-cancelled") and applied is False:
                return "cancelled"  # cancelled between the approval and the apply
            self._stage = Stage.VERIFYING
            await workflow.execute_activity_method(
                ChangeActivities.verify_change,
                cr_id,
                start_to_close_timeout=TERRAFORM_STEP,
                retry_policy=VERIFY_RETRY,
            )
        except ActivityError as failure:
            return await self._compensate(cr_id, f"{self._stage} failed: {_cause(failure)}")

        await workflow.execute_activity_method(
            ChangeActivities.complete_change,
            cr_id,
            start_to_close_timeout=DATABASE_STEP,
            retry_policy=DATABASE_RETRY,
        )
        # Added in step 3.3: workflows started before it never recorded this activity.
        if workflow.patched("record-in-inventory"):
            await self._record_in_inventory(cr_id)
        return "completed"

    async def _record_in_inventory(self, cr_id: str) -> None:
        """The change is live: the source of truth must say so. Never undoes the change."""
        try:
            await workflow.execute_activity_method(
                ChangeActivities.record_in_inventory,
                cr_id,
                start_to_close_timeout=DATABASE_STEP,
                retry_policy=INVENTORY_RETRY,
            )
        except ActivityError as failure:
            # The network is right and NetBox is behind: alert, a person reconciles them.
            workflow.logger.error("NetBox is out of date for %s: %s", cr_id, _cause(failure))

    async def _compensate(self, cr_id: str, reason: str) -> str:
        self._stage = Stage.ROLLING_BACK
        try:
            await workflow.execute_activity_method(
                ChangeActivities.rollback_change,
                RollbackRequest(cr_id, reason),
                start_to_close_timeout=TERRAFORM_STEP,
                retry_policy=ROLLBACK_RETRY,
            )
        except ActivityError as failure:
            await workflow.execute_activity_method(
                ChangeActivities.mark_rollback_failed,
                RollbackRequest(cr_id, f"rollback failed: {_cause(failure)}"),
                start_to_close_timeout=DATABASE_STEP,
                retry_policy=DATABASE_RETRY,
            )
            return "rollback_failed"
        return "rolled_back"

    async def _notify(self, cr_id: str) -> None:
        try:
            await workflow.execute_activity_method(
                ChangeActivities.notify_requester,
                cr_id,
                start_to_close_timeout=DATABASE_STEP,
                retry_policy=NOTIFY_RETRY,
            )
        except ActivityError:
            workflow.logger.warning("could not notify the requester of %s", cr_id)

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
                    retry_policy=DATABASE_RETRY,
                )
            self._decision_recorded = False
            decision = await workflow.execute_activity_method(
                ChangeActivities.resolve_decision,
                cr_id,
                start_to_close_timeout=DATABASE_STEP,
                retry_policy=DATABASE_RETRY,
            )
        return decision

    @workflow.signal(name=DECISION_SIGNAL)
    def decision_recorded(self) -> None:
        """An approver decided (ADR-0006): wake up and read the decision from the database."""
        self._decision_recorded = True

    @workflow.query(name=PROGRESS_QUERY)
    def progress(self) -> Progress:
        return Progress(stage=self._stage.value, approval_deadline=self._deadline)


def _cause(failure: ActivityError) -> str:
    """The message of the error raised in the activity, without Temporal's wrapping."""
    cause = failure.cause
    return cause.message if isinstance(cause, FailureError) else str(failure)
