"""Use cases on change requests: the only entry point for the API, the portal and the CLI."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID, uuid4

from netops.application.errors import NotFoundError, PermissionDeniedError
from netops.application.identity import Principal, Role
from netops.application.ports import Clock, Page, UnitOfWork
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.policy import ChangePolicy
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction, ChangeTarget


class ChangeRequestService:
    def __init__(
        self,
        *,
        uow: Callable[[], UnitOfWork],
        clock: Clock,
        policy: ChangePolicy,
        new_id: Callable[[], UUID] = uuid4,
    ) -> None:
        self._uow = uow
        self._clock = clock
        self._policy = policy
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
        return change_request

    def get(self, change_request_id: UUID) -> ChangeRequest:
        with self._uow() as uow:
            return self._load(uow, change_request_id)

    def search(
        self,
        *,
        status: ChangeRequestStatus | None = None,
        kind: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Page:
        with self._uow() as uow:
            return uow.change_requests.search(status=status, kind=kind, limit=limit, offset=offset)

    def approve(
        self, principal: Principal, change_request_id: UUID, *, comment: str | None = None
    ) -> ChangeRequest:
        principal.require(Role.APPROVER)
        with self._uow() as uow:
            change_request = self._load(uow, change_request_id)
            change_request.approve(principal.name, at=self._clock.now(), comment=comment)
            uow.change_requests.save(change_request)
            uow.commit()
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
        return change_request

    @staticmethod
    def _load(uow: UnitOfWork, change_request_id: UUID) -> ChangeRequest:
        change_request = uow.change_requests.get(change_request_id)
        if change_request is None:
            raise NotFoundError(f"change request {change_request_id} not found")
        return change_request
