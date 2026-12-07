"""Temporal activities: thin wrappers that call the application use cases.

They are synchronous (the database layer is) and run in the worker's thread pool.
Names are explicit so that tests can replace an activity by another function of the same name.

Errors are sorted here, because only here do we know what Temporal should do with them:
- business errors (invalid transition, unknown change) will fail the same way every time:
  non-retryable;
- the network or the inventory (NetBox) refusing the change for good: non-retryable;
- anything else (database down, API throttled, timeout): retried with the retry policy.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from netops.application.errors import InventoryError, NotFoundError, ProvisioningError
from netops.application.execution import ChangeExecutionService
from netops.domain.errors import DomainError


@dataclass(frozen=True)
class RollbackRequest:
    change_request_id: str
    reason: str


@dataclass(frozen=True)
class RefusalRequest:
    change_request_id: str
    reason: str


def _sorted_errors[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    @functools.wraps(function)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return function(*args, **kwargs)
        except (DomainError, NotFoundError) as exc:
            raise ApplicationError(str(exc), type=type(exc).__name__, non_retryable=True) from exc
        except (ProvisioningError, InventoryError) as exc:
            raise ApplicationError(
                str(exc), type=type(exc).__name__, non_retryable=not exc.transient
            ) from exc

    return wrapper


class ChangeActivities:
    def __init__(self, execution: ChangeExecutionService) -> None:
        self._execution = execution

    @activity.defn(name="plan_change")
    @_sorted_errors
    def plan_change(self, change_request_id: str) -> str:
        return self._execution.plan(UUID(change_request_id))

    @activity.defn(name="resolve_decision")
    @_sorted_errors
    def resolve_decision(self, change_request_id: str) -> str:
        return self._execution.decision(UUID(change_request_id)).value

    @activity.defn(name="expire_if_undecided")
    @_sorted_errors
    def expire_if_undecided(self, change_request_id: str) -> str:
        return self._execution.expire_if_undecided(UUID(change_request_id)).value

    @activity.defn(name="apply_change")
    @_sorted_errors
    def apply_change(self, change_request_id: str) -> bool:
        return self._execution.apply(UUID(change_request_id))

    @activity.defn(name="verify_change")
    @_sorted_errors
    def verify_change(self, change_request_id: str) -> None:
        # Raising (instead of returning False) lets the retry policy absorb flaky checks
        # right after a change; only a failure on the last attempt triggers the rollback.
        if not self._execution.verify(UUID(change_request_id)):
            raise ApplicationError("post-change verification failed", type="VerificationFailed")

    @activity.defn(name="complete_change")
    @_sorted_errors
    def complete_change(self, change_request_id: str) -> None:
        self._execution.complete(UUID(change_request_id))

    @activity.defn(name="record_in_inventory")
    @_sorted_errors
    def record_in_inventory(self, change_request_id: str) -> None:
        self._execution.record_in_inventory(UUID(change_request_id))

    @activity.defn(name="rollback_change")
    @_sorted_errors
    def rollback_change(self, request: RollbackRequest) -> None:
        self._execution.rollback(UUID(request.change_request_id), reason=request.reason)

    @activity.defn(name="mark_rollback_failed")
    @_sorted_errors
    def mark_rollback_failed(self, request: RollbackRequest) -> None:
        self._execution.mark_rollback_failed(UUID(request.change_request_id), reason=request.reason)

    @activity.defn(name="refuse_change")
    @_sorted_errors
    def refuse_change(self, request: RefusalRequest) -> None:
        self._execution.refuse_plan(UUID(request.change_request_id), reason=request.reason)

    @activity.defn(name="notify_requester")
    @_sorted_errors
    def notify_requester(self, change_request_id: str) -> None:
        self._execution.notify(UUID(change_request_id))

    def all(self) -> list[Callable[..., Any]]:
        return [
            self.plan_change,
            self.resolve_decision,
            self.expire_if_undecided,
            self.apply_change,
            self.verify_change,
            self.complete_change,
            self.record_in_inventory,
            self.rollback_change,
            self.mark_rollback_failed,
            self.refuse_change,
            self.notify_requester,
        ]
