"""Lifecycle of a change request: which status can follow which."""

import pytest

from netops.domain.change_request.status import (
    ALLOWED_TRANSITIONS,
    ChangeRequestStatus,
    can_transition,
)

S = ChangeRequestStatus

TERMINAL = {
    S.INVALID,
    S.REJECTED,
    S.EXPIRED,
    S.CANCELLED,
    S.COMPLETED,
    S.ROLLED_BACK,
    S.ROLLBACK_FAILED,
}


def test_every_status_has_an_entry_in_the_transition_table() -> None:
    assert set(ALLOWED_TRANSITIONS) == set(ChangeRequestStatus)


@pytest.mark.parametrize("status", sorted(TERMINAL))
def test_terminal_statuses_allow_no_transition(status: ChangeRequestStatus) -> None:
    assert status.is_terminal
    assert ALLOWED_TRANSITIONS[status] == frozenset()


@pytest.mark.parametrize("status", sorted(set(ChangeRequestStatus) - TERMINAL))
def test_non_terminal_statuses_allow_at_least_one_transition(status: ChangeRequestStatus) -> None:
    assert not status.is_terminal


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (S.SUBMITTED, S.VALIDATED),
        (S.SUBMITTED, S.INVALID),
        (S.VALIDATED, S.PLANNED),
        (S.VALIDATED, S.REJECTED),  # the network refuses to plan it
        (S.PLANNED, S.APPROVED),
        (S.PLANNED, S.REJECTED),
        (S.PLANNED, S.EXPIRED),
        (S.APPROVED, S.APPLYING),
        (S.APPLYING, S.VERIFYING),
        (S.APPLYING, S.ROLLING_BACK),
        (S.VERIFYING, S.COMPLETED),
        (S.VERIFYING, S.ROLLING_BACK),
        (S.ROLLING_BACK, S.ROLLED_BACK),
        (S.ROLLING_BACK, S.ROLLBACK_FAILED),
    ],
)
def test_allowed_transitions(current: ChangeRequestStatus, target: ChangeRequestStatus) -> None:
    assert can_transition(current, target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (S.SUBMITTED, S.APPROVED),  # cannot skip validation and plan
        (S.VALIDATED, S.APPROVED),  # cannot approve without a plan
        (S.PLANNED, S.APPLYING),  # cannot apply without approval
        (S.APPROVED, S.COMPLETED),  # cannot skip apply and verification
        (S.COMPLETED, S.ROLLING_BACK),  # a completed change is final
        (S.REJECTED, S.APPROVED),  # a rejection is final
    ],
)
def test_forbidden_transitions(current: ChangeRequestStatus, target: ChangeRequestStatus) -> None:
    assert not can_transition(current, target)


@pytest.mark.parametrize("status", [S.SUBMITTED, S.VALIDATED, S.PLANNED, S.APPROVED])
def test_a_change_can_be_cancelled_until_it_is_applied(status: ChangeRequestStatus) -> None:
    assert can_transition(status, S.CANCELLED)


@pytest.mark.parametrize("status", [S.APPLYING, S.VERIFYING, S.ROLLING_BACK])
def test_a_change_cannot_be_cancelled_once_apply_has_started(status: ChangeRequestStatus) -> None:
    assert not can_transition(status, S.CANCELLED)
