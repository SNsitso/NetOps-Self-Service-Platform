"""Use cases on change requests: the only entry point for the API, the portal and the CLI."""

from __future__ import annotations

import logging
from collections.abc import Callable
from uuid import UUID, uuid4

from netops.application.errors import NotFoundError, PermissionDeniedError
from netops.application.identity import Principal, Role
from netops.application.orchestration import ChangeOrchestrator, WorkflowProgress
from netops.application.ports import Clock, Page, UnitOfWork
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.policy import ChangePolicy
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction, ChangeTarget

log = logging.getLogger(__name__)


class ChangeRequestService:
    def __init__(
        self,
        *,
        uow: Callable[[], UnitOfWork],
        clock: Clock,
        policy: ChangePolicy,
        orchestrator: ChangeOrchestrator,
        new_id: Callable[[], UUID] = uuid4,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._policy = policy
        self._orchestrator = orchestrator
        self._new_id = new_id

    def submit(
        self,
        principal: Principal,
        *,
        action: ChangeAction,
        target: ChangeTarget,
        justification: str,
    ) -> ChangeRequest:
        """Record the request and screen it against the policy: VALIDATED or INVALID.

        An invalid request is persisted too: refused requests are part of the audit trail.
        """
        principal.require(Role.REQUESTER)
        now = self._clock.now()
        change_request = ChangeRequest.submit(
            id=self._new_id(),
            requester=principal.name,
            action=action,
            target=target,
            justification=justification,
            at=now,
        )
        with self._uow() as uow:
            pending = uow.change_requests.find_active_for(target)
            self._policy.screen(change_request, pending=pending, at=now)
            uow.change_requests.add(change_request)
            uow.commit()
        if change_request.status is ChangeRequestStatus.VALIDATED:
            self._start_workflow(change_request.id)
        return change_request

    def resume_pending(self) -> int:
        """Start the workflows that are missing (workflow engine down at submission time).

        Safe to run at any time: starting an existing workflow is a no-op.
        """
        with self._uow() as uow:
            page = uow.change_requests.search(
                status=ChangeRequestStatus.VALIDATED, kind=None, limit=1000, offset=0
            )
        for change_request in page.items:
            self._orchestrator.start(change_request.id)
        return len(page.items)

    def progress(self, change_request_id: UUID) -> WorkflowProgress:
        self.get(change_request_id)  # 404 for an unknown change request
        progress = self._orchestrator.progress(change_request_id)
        if progress is None:
            raise NotFoundError(f"change request {change_request_id} has no workflow")
        return progress

    def get(self, change_request_id: UUID) -> ChangeRequest:
        with self._uow() as uow:
            return self._load(uow, change_request_id)

    def search(
        self,
        *,
        status: ChangeRequestStatus | None = None,
        kind: str | None = None,
        requester: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Page:
        with self._uow() as uow:
            return uow.change_requests.search(
                status=status, kind=kind, requester=requester, limit=limit, offset=offset
            )

    def approve(
        self, principal: Principal, change_request_id: UUID, *, comment: str | None = None
    ) -> ChangeRequest:
        principal.require(Role.APPROVER)
        with self._uow() as uow:
            change_request = self._load(uow, change_request_id)
            change_request.approve(principal.name, at=self._clock.now(), comment=comment)
            uow.change_requests.save(change_request)
            uow.commit()
        self._signal_decision(change_request_id)
        return change_request

    def reject(
        self, principal: Principal, change_request_id: UUID, *, reason: str
    ) -> ChangeRequest:
        principal.require(Role.APPROVER)
        with self._uow() as uow:
            change_request = self._load(uow, change_request_id)
            change_request.reject(principal.name, reason=reason, at=self._clock.now())
            uow.change_requests.save(change_request)
            uow.commit()
        self._signal_decision(change_request_id)
        return change_request

    def cancel(
        self, principal: Principal, change_request_id: UUID, *, reason: str
    ) -> ChangeRequest:
        """The requester can cancel their own change; an approver can cancel any change."""
        with self._uow() as uow:
            change_request = self._load(uow, change_request_id)
            if principal.name != change_request.requester and not principal.has(Role.APPROVER):
                raise PermissionDeniedError("only the requester or an approver can cancel")
            change_request.cancel(principal.name, reason=reason, at=self._clock.now())
            uow.change_requests.save(change_request)
            uow.commit()
        self._signal_decision(change_request_id)
        return change_request

    def _start_workflow(self, change_request_id: UUID) -> None:
        # The change is safely recorded: if the workflow engine is down, `resume_pending`
        # starts the workflow later. Never fail the request for that.
        try:
            self._orchestrator.start(change_request_id)
        except Exception:
            log.exception("could not start the workflow of change request %s", change_request_id)

    def _signal_decision(self, change_request_id: UUID) -> None:
        # ADR-0006: the decision is in the database; a lost signal only delays the workflow
        # until its approval deadline, when it reads the decision anyway.
        try:
            self._orchestrator.decision_recorded(change_request_id)
        except Exception:
            log.exception("could not signal the workflow of change request %s", change_request_id)

    @staticmethod
    def _load(uow: UnitOfWork, change_request_id: UUID) -> ChangeRequest:
        change_request = uow.change_requests.get(change_request_id)
        if change_request is None:
            raise NotFoundError(f"change request {change_request_id} not found")
        return change_request
