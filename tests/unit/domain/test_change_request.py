"""ChangeRequest aggregate: creation, transitions, history and business rules."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction
from netops.domain.errors import (
    InvalidTransitionError,
    InvalidValueError,
    SegregationOfDutiesError,
)
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.shared.network import Cidr, PortRange, Protocol
from netops.domain.shared.policy import Violation
from tests.fakes import PLAN

S = ChangeRequestStatus
T0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
RULE = FirewallRule(
    security_group="billing-frontend",
    direction=Direction.INGRESS,
    protocol=Protocol.TCP,
    ports=PortRange.single(443),
    peer=Cidr.parse("10.20.0.0/16"),
)


def submit(requester: str = "alice", at: datetime = T0) -> ChangeRequest:
    return ChangeRequest.submit(
        id=uuid4(),
        requester=requester,
        action=ChangeAction.CREATE,
        target=RULE,
        justification="Open HTTPS for the billing frontend",
        at=at,
    )


def planned(requester: str = "alice") -> ChangeRequest:
    cr = submit(requester)
    cr.validate(at=T0 + timedelta(seconds=1))
    cr.mark_planned(plan=PLAN, at=T0 + timedelta(seconds=2))
    return cr


class TestSubmit:
    def test_a_new_request_is_submitted_with_one_history_entry(self) -> None:
        cr = submit()

        assert cr.status is S.SUBMITTED
        assert cr.created_at == T0
        assert cr.updated_at == T0
        assert len(cr.history) == 1
        entry = cr.history[0]
        assert entry.from_status is None
        assert entry.to_status is S.SUBMITTED
        assert entry.actor == "alice"
        assert cr.action is ChangeAction.CREATE
        assert cr.target == RULE
        assert cr.kind == "firewall_rule"

    def test_requester_is_required(self) -> None:
        with pytest.raises(InvalidValueError, match="requester"):
            submit(requester="  ")

    @pytest.mark.parametrize("justification", ["", "too short", "x" * 1001])
    def test_justification_must_be_meaningful(self, justification: str) -> None:
        with pytest.raises(InvalidValueError, match="justification"):
            ChangeRequest.submit(
                id=uuid4(),
                requester="alice",
                action=ChangeAction.CREATE,
                target=RULE,
                justification=justification,
                at=T0,
            )

    def test_timestamps_must_be_timezone_aware(self) -> None:
        with pytest.raises(InvalidValueError, match="timezone"):
            submit(at=datetime(2026, 12, 7, 9, 0))  # naive on purpose


class TestHappyPath:
    def test_full_lifecycle_up_to_completed(self) -> None:
        cr = planned()
        cr.approve("bob", at=T0 + timedelta(minutes=5))
        cr.start_apply(at=T0 + timedelta(minutes=6))
        cr.start_verification(at=T0 + timedelta(minutes=7))
        cr.complete(at=T0 + timedelta(minutes=8))

        assert cr.status is S.COMPLETED
        assert cr.status.is_terminal
        assert cr.approver == "bob"
        assert cr.updated_at == T0 + timedelta(minutes=8)
        assert [h.to_status for h in cr.history] == [
            S.SUBMITTED,
            S.VALIDATED,
            S.PLANNED,
            S.APPROVED,
            S.APPLYING,
            S.VERIFYING,
            S.COMPLETED,
        ]

    def test_history_records_who_did_what(self) -> None:
        cr = planned()
        cr.approve("bob", at=T0 + timedelta(minutes=5))

        last = cr.history[-1]
        assert (last.from_status, last.to_status, last.actor) == (S.PLANNED, S.APPROVED, "bob")
        assert last.reason is None

    def test_an_approval_comment_is_kept_in_the_history(self) -> None:
        cr = planned()
        cr.approve("bob", at=T0 + timedelta(minutes=5), comment="  Checked with the SRE team ")

        assert cr.history[-1].reason == "Checked with the SRE team"


class TestPlan:
    def test_the_plan_is_kept_for_the_approver(self) -> None:
        cr = submit()
        assert cr.plan is None
        cr.validate(at=T0)
        cr.mark_planned(plan="  + aws_security_group_rule.this  ", at=T0)

        assert cr.plan == "+ aws_security_group_rule.this"

    def test_a_plan_cannot_be_empty(self) -> None:
        cr = submit()
        cr.validate(at=T0)
        with pytest.raises(InvalidValueError, match="plan"):
            cr.mark_planned(plan="  ", at=T0)
        assert cr.status is S.VALIDATED


class TestRulesOnApproval:
    def test_requester_cannot_approve_their_own_change(self) -> None:
        cr = planned(requester="alice")

        with pytest.raises(SegregationOfDutiesError):
            cr.approve("alice", at=T0 + timedelta(minutes=5))
        assert cr.status is S.PLANNED

    def test_requester_cannot_reject_their_own_change(self) -> None:
        cr = planned(requester="alice")

        with pytest.raises(SegregationOfDutiesError):
            cr.reject("alice", reason="changed my mind", at=T0 + timedelta(minutes=5))

    def test_rejection_requires_a_reason(self) -> None:
        cr = planned()

        with pytest.raises(InvalidValueError, match="reason"):
            cr.reject("bob", reason=" ", at=T0 + timedelta(minutes=5))

    def test_rejection_is_final_and_keeps_the_reason(self) -> None:
        cr = planned()
        cr.reject("bob", reason="Port 22 must not be open to the internet", at=T0)

        assert cr.status is S.REJECTED
        assert cr.history[-1].reason == "Port 22 must not be open to the internet"
        with pytest.raises(InvalidTransitionError):
            cr.approve("bob", at=T0)

    def test_the_platform_refuses_a_change_it_cannot_plan(self) -> None:
        cr = submit()
        cr.validate(at=T0)
        cr.refuse_plan(reason="Terraform: security group not managed by the platform", at=T0)

        assert cr.status is S.REJECTED
        assert cr.history[-1].actor == "system"
        assert cr.history[-1].reason == "Terraform: security group not managed by the platform"
        assert cr.approver is None

    def test_only_a_validated_change_can_have_its_plan_refused(self) -> None:
        with pytest.raises(InvalidTransitionError):
            planned().refuse_plan(reason="too late", at=T0)
        with pytest.raises(InvalidValueError, match="reason"):
            cr = submit()
            cr.validate(at=T0)
            cr.refuse_plan(reason=" ", at=T0)

    def test_cannot_approve_before_the_plan_exists(self) -> None:
        cr = submit()
        cr.validate(at=T0)

        with pytest.raises(InvalidTransitionError) as exc_info:
            cr.approve("bob", at=T0)
        assert exc_info.value.current is S.VALIDATED
        assert exc_info.value.target is S.APPROVED

    def test_an_unanswered_approval_expires(self) -> None:
        cr = planned()
        cr.expire(at=T0 + timedelta(days=3))

        assert cr.status is S.EXPIRED


class TestValidation:
    def test_invalid_request_keeps_its_violations(self) -> None:
        cr = submit()
        violation = Violation("FW-001", "world-open ingress")
        cr.invalidate([violation], at=T0)

        assert cr.status is S.INVALID
        assert cr.violations == (violation,)

    def test_invalidate_requires_at_least_one_violation(self) -> None:
        cr = submit()

        with pytest.raises(InvalidValueError, match="violation"):
            cr.invalidate([], at=T0)


class TestCancel:
    def test_requester_can_cancel_before_apply(self) -> None:
        cr = planned()
        cr.cancel("alice", reason="No longer needed", at=T0)

        assert cr.status is S.CANCELLED
        assert cr.history[-1].actor == "alice"

    def test_cannot_cancel_once_apply_has_started(self) -> None:
        cr = planned()
        cr.approve("bob", at=T0)
        cr.start_apply(at=T0)

        with pytest.raises(InvalidTransitionError):
            cr.cancel("alice", reason="Too late", at=T0)


class TestRollback:
    def test_failed_verification_triggers_a_rollback(self) -> None:
        cr = planned()
        cr.approve("bob", at=T0)
        cr.start_apply(at=T0)
        cr.start_verification(at=T0)
        cr.start_rollback(reason="HTTPS check failed", at=T0)
        cr.mark_rolled_back(at=T0)

        assert cr.status is S.ROLLED_BACK
        assert [h.to_status for h in cr.history][-2:] == [S.ROLLING_BACK, S.ROLLED_BACK]

    def test_failed_rollback_is_recorded_with_its_reason(self) -> None:
        cr = planned()
        cr.approve("bob", at=T0)
        cr.start_apply(at=T0)
        cr.start_rollback(reason="terraform apply failed", at=T0)
        cr.mark_rollback_failed(reason="state lock held", at=T0)

        assert cr.status is S.ROLLBACK_FAILED
        assert cr.history[-1].reason == "state lock held"


class TestIdentity:
    def test_two_requests_are_equal_only_if_they_have_the_same_id(self) -> None:
        first = submit()
        second = submit()

        assert first != second
        assert first == first
        assert len({first, second}) == 2

    def test_history_cannot_be_modified_from_outside(self) -> None:
        cr = submit()

        assert isinstance(cr.history, tuple)

    def test_a_change_request_is_never_equal_to_another_type(self) -> None:
        cr = submit()

        assert cr != str(cr.id)
        assert "submitted" in repr(cr)
