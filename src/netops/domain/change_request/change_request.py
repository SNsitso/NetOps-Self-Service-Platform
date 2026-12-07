"""ChangeRequest aggregate root.

A change request is the unit of work of the platform: one requested network change, its
decision and its execution. Every status change goes through `_transition`, which enforces the
lifecycle defined in `status.py` and appends an entry to the history (audit trail).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from netops.domain.change_request.status import ChangeRequestStatus, can_transition
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.errors import (
    InvalidTransitionError,
    InvalidValueError,
    SegregationOfDutiesError,
)
from netops.domain.shared.policy import Violation

SYSTEM_ACTOR = "system"
JUSTIFICATION_MIN_LENGTH = 10
JUSTIFICATION_MAX_LENGTH = 1000

_S = ChangeRequestStatus


@dataclass(frozen=True, slots=True)
class StatusChange:
    """One entry of the audit trail: who moved the request from which status to which, when."""

    from_status: ChangeRequestStatus | None
    to_status: ChangeRequestStatus
    at: datetime
    actor: str
    reason: str | None = None


def _require_aware(at: datetime) -> datetime:
    if at.tzinfo is None or at.utcoffset() is None:
        raise InvalidValueError("timestamps must be timezone-aware")
    return at


def _require_text(value: str, field: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise InvalidValueError(f"{field} must not be empty")
    return cleaned


class ChangeRequest:
    """Aggregate root. Two change requests are the same entity if they have the same id."""

    def __init__(
        self,
        *,
        id: UUID,
        requester: str,
        action: ChangeAction,
        target: ChangeTarget,
        justification: str,
        status: ChangeRequestStatus,
        created_at: datetime,
        updated_at: datetime,
        history: Iterable[StatusChange],
        approver: str | None = None,
        violations: Iterable[Violation] = (),
        plan: str | None = None,
    ) -> None:
        self.id = id
        self.requester = requester
        self.action = action
        self.target = target
        self.justification = justification
        self._status = status
        self.created_at = created_at
        self._updated_at = updated_at
        self._history = list(history)
        self._approver = approver
        self._violations = tuple(violations)
        self._plan = plan

    # ------------------------------------------------------------------ creation

    @classmethod
    def submit(
        cls,
        *,
        id: UUID,
        requester: str,
        action: ChangeAction,
        target: ChangeTarget,
        justification: str,
        at: datetime,
    ) -> ChangeRequest:
        requester = _require_text(requester, "requester")
        justification = justification.strip()
        if not JUSTIFICATION_MIN_LENGTH <= len(justification) <= JUSTIFICATION_MAX_LENGTH:
            raise InvalidValueError(
                f"justification must be between {JUSTIFICATION_MIN_LENGTH} and "
                f"{JUSTIFICATION_MAX_LENGTH} characters"
            )
        at = _require_aware(at)
        return cls(
            id=id,
            requester=requester,
            action=action,
            target=target,
            justification=justification,
            status=_S.SUBMITTED,
            created_at=at,
            updated_at=at,
            history=[StatusChange(None, _S.SUBMITTED, at, requester)],
        )

    # ------------------------------------------------------------------ read-only state

    @property
    def kind(self) -> str:
        """firewall_rule, dns_record or lb_backend."""
        return self.target.KIND

    @property
    def status(self) -> ChangeRequestStatus:
        return self._status

    @property
    def updated_at(self) -> datetime:
        return self._updated_at

    @property
    def approver(self) -> str | None:
        return self._approver

    @property
    def violations(self) -> tuple[Violation, ...]:
        return self._violations

    @property
    def plan(self) -> str | None:
        """What will change on the network (Terraform plan), shown to the approver."""
        return self._plan

    @property
    def history(self) -> tuple[StatusChange, ...]:
        return tuple(self._history)

    # ------------------------------------------------------------------ validation

    def validate(self, *, at: datetime) -> None:
        self._transition(_S.VALIDATED, actor=SYSTEM_ACTOR, at=at)

    def invalidate(self, violations: Iterable[Violation], *, at: datetime) -> None:
        found = tuple(violations)
        if not found:
            raise InvalidValueError("an invalid change request needs at least one violation")
        reason = "; ".join(str(v) for v in found)
        self._transition(_S.INVALID, actor=SYSTEM_ACTOR, at=at, reason=reason)
        self._violations = found

    def mark_planned(self, *, plan: str, at: datetime) -> None:
        plan = _require_text(plan, "plan")
        self._transition(_S.PLANNED, actor=SYSTEM_ACTOR, at=at)
        self._plan = plan

    def refuse_plan(self, *, reason: str, at: datetime) -> None:
        """The network refuses to plan the change (unknown resource, provider error...)."""
        reason = _require_text(reason, "reason")
        if self._status is not _S.VALIDATED:
            # planned -> rejected exists, but it is an approver's decision, not the system's.
            raise InvalidTransitionError(self._status, _S.REJECTED)
        self._transition(_S.REJECTED, actor=SYSTEM_ACTOR, at=at, reason=reason)

    # ------------------------------------------------------------------ decision

    def approve(self, approver: str, *, at: datetime, comment: str | None = None) -> None:
        approver = self._require_other_than_requester(approver)
        comment = comment.strip() if comment else None
        self._transition(_S.APPROVED, actor=approver, at=at, reason=comment or None)
        self._approver = approver

    def reject(self, approver: str, *, reason: str, at: datetime) -> None:
        approver = self._require_other_than_requester(approver)
        reason = _require_text(reason, "reason")
        self._transition(_S.REJECTED, actor=approver, at=at, reason=reason)
        self._approver = approver

    def expire(self, *, at: datetime) -> None:
        self._transition(_S.EXPIRED, actor=SYSTEM_ACTOR, at=at, reason="approval timed out")

    def cancel(self, actor: str, *, reason: str, at: datetime) -> None:
        actor = _require_text(actor, "actor")
        reason = _require_text(reason, "reason")
        self._transition(_S.CANCELLED, actor=actor, at=at, reason=reason)

    # ------------------------------------------------------------------ execution

    def start_apply(self, *, at: datetime) -> None:
        self._transition(_S.APPLYING, actor=SYSTEM_ACTOR, at=at)

    def start_verification(self, *, at: datetime) -> None:
        self._transition(_S.VERIFYING, actor=SYSTEM_ACTOR, at=at)

    def complete(self, *, at: datetime) -> None:
        self._transition(_S.COMPLETED, actor=SYSTEM_ACTOR, at=at)

    def start_rollback(self, *, reason: str, at: datetime) -> None:
        reason = _require_text(reason, "reason")
        self._transition(_S.ROLLING_BACK, actor=SYSTEM_ACTOR, at=at, reason=reason)

    def mark_rolled_back(self, *, at: datetime) -> None:
        self._transition(_S.ROLLED_BACK, actor=SYSTEM_ACTOR, at=at)

    def mark_rollback_failed(self, *, reason: str, at: datetime) -> None:
        reason = _require_text(reason, "reason")
        self._transition(_S.ROLLBACK_FAILED, actor=SYSTEM_ACTOR, at=at, reason=reason)

    # ------------------------------------------------------------------ internals

    def _require_other_than_requester(self, approver: str) -> str:
        approver = _require_text(approver, "approver")
        if approver == self.requester:
            raise SegregationOfDutiesError("the requester of a change cannot approve or reject it")
        return approver

    def _transition(
        self,
        target: ChangeRequestStatus,
        *,
        actor: str,
        at: datetime,
        reason: str | None = None,
    ) -> None:
        at = _require_aware(at)
        if not can_transition(self._status, target):
            raise InvalidTransitionError(self._status, target)
        self._history.append(StatusChange(self._status, target, at, actor, reason))
        self._status = target
        self._updated_at = at

    # ------------------------------------------------------------------ identity

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ChangeRequest):
            return NotImplemented
        return self.id == other.id

    def __hash__(self) -> int:
        return hash(self.id)

    def __repr__(self) -> str:
        return (
            f"ChangeRequest(id={self.id}, {self.action} {self.kind}, status={self._status}, "
            f"requester={self.requester!r})"
        )
