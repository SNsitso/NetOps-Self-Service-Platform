"""Use cases that carry out an approved change. Called by the workflow activities.

Every method is idempotent: Temporal runs an activity at least once, so a step may run
again after it succeeded (worker crash, lost result). Running it again must be harmless.

Long network operations (plan, apply, verify, rollback) run outside any database
transaction: a Terraform run can last minutes, and a transaction must stay short.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from netops.application.errors import InventoryError, NotFoundError
from netops.application.inventory import InventoryGuard
from netops.application.ports import (
    Clock,
    NetworkInventory,
    NetworkProvisioner,
    Notifier,
    UnitOfWork,
)
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.status import ChangeRequestStatus

S = ChangeRequestStatus


class ChangeExecutionService:
    def __init__(
        self,
        *,
        uow: Callable[[], UnitOfWork],
        clock: Clock,
        provisioner: NetworkProvisioner,
        notifier: Notifier,
        inventory: NetworkInventory | None = None,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._provisioner = provisioner
        self._notifier = notifier
        # None: no source of truth configured, nothing is checked or recorded
        self._inventory = InventoryGuard(inventory) if inventory is not None else None

    def plan(self, change_request_id: UUID) -> str:
        """The plan, or "" if the change was cancelled before it could be planned."""
        change_request = self._read(change_request_id)
        if change_request.status is S.PLANNED and change_request.plan:
            return change_request.plan  # already planned: a retry, keep the plan approved on
        if change_request.status is S.CANCELLED:
            return ""  # the workflow reads the decision next and stops
        if self._inventory is not None:
            # Checked when the change is about to be planned, not when it is submitted: the
            # API keeps working when NetBox is down, and the check sees the latest inventory.
            violations = self._inventory.violations(change_request)
            if violations:
                raise InventoryError("; ".join(str(v) for v in violations))
        plan = self._provisioner.plan(change_request)
        self._update(
            change_request_id,
            lambda cr: cr.mark_planned(plan=plan, at=self._clock.now()),
            unless=S.PLANNED,
        )
        return plan

    def refuse_plan(self, change_request_id: UUID, *, reason: str) -> None:
        """The change cannot be planned (inventory or network said no): rejected by the system."""
        if self._read(change_request_id).status is S.CANCELLED:
            return  # cancelled while the plan was failing: the person's decision stands
        self._update(
            change_request_id,
            lambda cr: cr.refuse_plan(reason=reason, at=self._clock.now()),
            unless=S.REJECTED,
        )

    def decision(self, change_request_id: UUID) -> ChangeRequestStatus:
        """The decision recorded by the API (ADR-0006): the database is the source of truth."""
        return self._read(change_request_id).status

    def expire_if_undecided(self, change_request_id: UUID) -> ChangeRequestStatus:
        """Called when the approval deadline passes.

        Expires the change only if nobody decided. If an approval won the race, it stands:
        the change goes on. A concurrent write raises ConflictError, and the retry reads
        the new status.
        """
        with self._uow() as uow:
            change_request = uow.change_requests.get(change_request_id)
            if change_request is None:
                raise NotFoundError(f"change request {change_request_id} not found")
            if change_request.status is S.PLANNED:
                change_request.expire(at=self._clock.now())
                uow.change_requests.save(change_request)
                uow.commit()
            return change_request.status

    def apply(self, change_request_id: UUID) -> bool:
        """Apply the change; False if it was cancelled after approval, before the apply."""
        # The status is committed before touching the network: if the worker dies during
        # the apply, the change request shows that the network may have been modified.
        # On a retry the status is already APPLYING and the apply runs again: Terraform
        # converges to the desired state, so applying twice is safe.
        if self._read(change_request_id).status is S.CANCELLED:
            return False
        change_request = self._update(
            change_request_id, lambda cr: cr.start_apply(at=self._clock.now()), unless=S.APPLYING
        )
        self._provisioner.apply(change_request)
        return True

    def verify(self, change_request_id: UUID) -> bool:
        change_request = self._update(
            change_request_id,
            lambda cr: cr.start_verification(at=self._clock.now()),
            unless=S.VERIFYING,
        )
        return self._provisioner.verify(change_request)

    def complete(self, change_request_id: UUID) -> None:
        self._update(
            change_request_id, lambda cr: cr.complete(at=self._clock.now()), unless=S.COMPLETED
        )

    def record_in_inventory(self, change_request_id: UUID) -> None:
        """Tell the source of truth about a completed change (idempotent)."""
        change_request = self._read(change_request_id)
        if self._inventory is not None and change_request.status is S.COMPLETED:
            self._inventory.record(change_request)

    def rollback(self, change_request_id: UUID, *, reason: str) -> None:
        """Compensation (Saga): restore the network as it was before the apply."""
        if self._read(change_request_id).status is S.ROLLED_BACK:
            return
        change_request = self._update(
            change_request_id,
            lambda cr: cr.start_rollback(reason=reason, at=self._clock.now()),
            unless=S.ROLLING_BACK,
        )
        self._provisioner.rollback(change_request)
        self._update(change_request_id, lambda cr: cr.mark_rolled_back(at=self._clock.now()))

    def mark_rollback_failed(self, change_request_id: UUID, *, reason: str) -> None:
        """The rollback itself failed: the network is in an unknown state, a person must act."""

        def fail(cr: ChangeRequest) -> None:
            now = self._clock.now()
            if cr.status in {S.APPLYING, S.VERIFYING}:
                # The rollback failed before it could even be recorded (database down...):
                # record the attempt, so the history tells the whole story.
                cr.start_rollback(reason=reason, at=now)
            cr.mark_rollback_failed(reason=reason, at=now)

        self._update(change_request_id, fail, unless=S.ROLLBACK_FAILED)

    def notify(self, change_request_id: UUID) -> None:
        change_request = self._read(change_request_id)
        self._notifier.notify(change_request, _message(change_request))

    def _read(self, change_request_id: UUID) -> ChangeRequest:
        with self._uow() as uow:
            change_request = uow.change_requests.get(change_request_id)
        if change_request is None:
            raise NotFoundError(f"change request {change_request_id} not found")
        return change_request

    def _update(
        self,
        change_request_id: UUID,
        change: Callable[[ChangeRequest], None],
        *,
        unless: ChangeRequestStatus | None = None,
    ) -> ChangeRequest:
        """Apply `change` and commit, unless the change request is already in `unless`."""
        with self._uow() as uow:
            change_request = uow.change_requests.get(change_request_id)
            if change_request is None:
                raise NotFoundError(f"change request {change_request_id} not found")
            if change_request.status is not unless:
                change(change_request)
                uow.change_requests.save(change_request)
                uow.commit()
        return change_request


def _message(change_request: ChangeRequest) -> str:
    what = f"{change_request.action} {change_request.kind.replace('_', ' ')}"
    match change_request.status:
        case S.COMPLETED:
            return f"Your change ({what}) is live."
        case S.ROLLED_BACK:
            reason = change_request.history[-2].reason  # the ROLLING_BACK entry says why
            return f"Your change ({what}) failed and was rolled back: {reason}."
        case S.ROLLBACK_FAILED:
            return (
                f"Your change ({what}) failed and could not be rolled back: "
                "the network team is on it."
            )
        case S.REJECTED:
            return f"Your change ({what}) was rejected: {change_request.history[-1].reason}."
        case S.EXPIRED:
            return f"Your change ({what}) expired: nobody approved it in time."
        case _:
            return f"Your change ({what}) is now {change_request.status}."
