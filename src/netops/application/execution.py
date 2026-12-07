"""Use cases that carry out an approved change. Called by the workflow activities.

Long network operations (plan, apply, verify) run outside any database transaction:
a Terraform run can last minutes, and a transaction must stay short.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from netops.application.errors import NotFoundError
from netops.application.ports import Clock, NetworkProvisioner, UnitOfWork
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.status import ChangeRequestStatus


class ChangeExecutionService:
    def __init__(
        self,
        *,
        uow: Callable[[], UnitOfWork],
        clock: Clock,
        provisioner: NetworkProvisioner,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._provisioner = provisioner

    def plan(self, change_request_id: UUID) -> str:
        plan = self._provisioner.plan(self._read(change_request_id))
        self._update(change_request_id, lambda cr: cr.mark_planned(plan=plan, at=self._clock.now()))
        return plan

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
            if change_request.status is ChangeRequestStatus.PLANNED:
                change_request.expire(at=self._clock.now())
                uow.change_requests.save(change_request)
                uow.commit()
            return change_request.status

    def apply(self, change_request_id: UUID) -> None:
        # The status is committed before touching the network: if the worker dies during
        # the apply, the change request shows that the network may have been modified.
        change_request = self._update(
            change_request_id, lambda cr: cr.start_apply(at=self._clock.now())
        )
        self._provisioner.apply(change_request)

    def verify(self, change_request_id: UUID) -> bool:
        change_request = self._update(
            change_request_id, lambda cr: cr.start_verification(at=self._clock.now())
        )
        return self._provisioner.verify(change_request)

    def complete(self, change_request_id: UUID) -> None:
        self._update(change_request_id, lambda cr: cr.complete(at=self._clock.now()))

    def _read(self, change_request_id: UUID) -> ChangeRequest:
        with self._uow() as uow:
            change_request = uow.change_requests.get(change_request_id)
        if change_request is None:
            raise NotFoundError(f"change request {change_request_id} not found")
        return change_request

    def _update(
        self, change_request_id: UUID, change: Callable[[ChangeRequest], None]
    ) -> ChangeRequest:
        with self._uow() as uow:
            change_request = uow.change_requests.get(change_request_id)
            if change_request is None:
                raise NotFoundError(f"change request {change_request_id} not found")
            change(change_request)
            uow.change_requests.save(change_request)
            uow.commit()
        return change_request
