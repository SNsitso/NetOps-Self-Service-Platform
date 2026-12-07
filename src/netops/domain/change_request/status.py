"""Lifecycle of a change request.

submitted -> validated -> planned -> approved -> applying -> verifying -> completed
    |            |           |           |          |            |
    v            v           +-> rejected           +------------+-> rolling_back
 invalid      rejected       +-> expired                               |       |
           (plan refused)                                              v       v
cancelled <------ (submitted, validated, planned, approved)      rolled_back  rollback_failed
"""

from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Final


class ChangeRequestStatus(StrEnum):
    SUBMITTED = "submitted"
    INVALID = "invalid"
    VALIDATED = "validated"
    PLANNED = "planned"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"
    APPLYING = "applying"
    VERIFYING = "verifying"
    COMPLETED = "completed"
    ROLLING_BACK = "rolling_back"
    ROLLED_BACK = "rolled_back"
    ROLLBACK_FAILED = "rollback_failed"

    @property
    def is_terminal(self) -> bool:
        """A terminal status is final: nothing can happen to the change request any more."""
        return not ALLOWED_TRANSITIONS[self]


_S = ChangeRequestStatus

# Single source of truth for the lifecycle. Anything not listed here is forbidden.
ALLOWED_TRANSITIONS: Final[Mapping[ChangeRequestStatus, frozenset[ChangeRequestStatus]]] = (
    MappingProxyType(
        {
            _S.SUBMITTED: frozenset({_S.VALIDATED, _S.INVALID, _S.CANCELLED}),
            _S.VALIDATED: frozenset({_S.PLANNED, _S.REJECTED, _S.CANCELLED}),
            _S.PLANNED: frozenset({_S.APPROVED, _S.REJECTED, _S.EXPIRED, _S.CANCELLED}),
            _S.APPROVED: frozenset({_S.APPLYING, _S.CANCELLED}),
            _S.APPLYING: frozenset({_S.VERIFYING, _S.ROLLING_BACK}),
            _S.VERIFYING: frozenset({_S.COMPLETED, _S.ROLLING_BACK}),
            _S.ROLLING_BACK: frozenset({_S.ROLLED_BACK, _S.ROLLBACK_FAILED}),
            _S.INVALID: frozenset(),
            _S.REJECTED: frozenset(),
            _S.EXPIRED: frozenset(),
            _S.CANCELLED: frozenset(),
            _S.COMPLETED: frozenset(),
            _S.ROLLED_BACK: frozenset(),
            _S.ROLLBACK_FAILED: frozenset(),
        }
    )
)


def can_transition(current: ChangeRequestStatus, target: ChangeRequestStatus) -> bool:
    return target in ALLOWED_TRANSITIONS[current]
