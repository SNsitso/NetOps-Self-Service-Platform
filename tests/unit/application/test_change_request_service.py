"""Use cases on change requests, with in-memory adapters."""

from uuid import uuid4

import pytest

from netops.application.change_requests import ChangeRequestService
from netops.application.errors import NotFoundError, PermissionDeniedError
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.policy import ChangePolicy
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction
from netops.domain.errors import InvalidTransitionError, SegregationOfDutiesError
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.shared.network import Cidr, PortRange, Protocol
from tests.fakes import (
    ALICE,
    BOB,
    CAROL,
    NOBODY,
    PLAN,
    T0,
    FakeOrchestrator,
    FixedClock,
    InMemoryUnitOfWork,
)

S = ChangeRequestStatus


def rule(peer: str = "10.20.0.0/16", port: int = 443) -> FirewallRule:
    return FirewallRule(
        security_group="payments-api",
        direction=Direction.INGRESS,
        protocol=Protocol.TCP,
        ports=PortRange.single(port),
        peer=Cidr.parse(peer),
    )


@pytest.fixture
def uow() -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def service(uow: InMemoryUnitOfWork, clock: FixedClock) -> ChangeRequestService:
    return ChangeRequestService(
        uow=uow, clock=clock, policy=ChangePolicy(), orchestrator=FakeOrchestrator()
    )


def submit(service: ChangeRequestService, target: FirewallRule | None = None) -> ChangeRequest:
    return service.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=target or rule(),
        justification="Billing needs the payments API",
    )


def planned(service: ChangeRequestService, uow: InMemoryUnitOfWork) -> ChangeRequest:
    """Planning arrives with the Temporal workflow (phase 2); simulate it here."""
    cr = submit(service)
    cr.mark_planned(plan=PLAN, at=T0)
    uow.change_requests.save(cr)
    return cr


class TestSubmit:
    def test_a_valid_change_is_validated_and_stored(
        self, service: ChangeRequestService, uow: InMemoryUnitOfWork
    ) -> None:
        cr = submit(service)

        assert cr.status is S.VALIDATED
        assert cr.requester == "alice"
        assert cr.created_at == T0
        assert uow.change_requests.get(cr.id) == cr
        assert uow.committed == 1

    def test_a_change_breaking_the_policy_is_stored_as_invalid(
        self, service: ChangeRequestService, uow: InMemoryUnitOfWork
    ) -> None:
        cr = submit(service, rule(peer="0.0.0.0/0", port=22))

        assert cr.status is S.INVALID
        assert {v.code for v in cr.violations} == {"FW-001", "FW-003"}
        stored = uow.change_requests.get(cr.id)
        assert stored is not None and stored.status is S.INVALID

    def test_a_second_change_on_the_same_resource_conflicts(
        self, service: ChangeRequestService
    ) -> None:
        first = submit(service)
        second = submit(service)

        assert second.status is S.INVALID
        assert [v.code for v in second.violations] == ["CHG-001"]
        assert str(first.id) in second.violations[0].message

    def test_only_requesters_can_submit(
        self, service: ChangeRequestService, uow: InMemoryUnitOfWork
    ) -> None:
        with pytest.raises(PermissionDeniedError, match="requester"):
            service.submit(
                BOB, action=ChangeAction.CREATE, target=rule(), justification="Not my job at all"
            )
        assert uow.committed == 0


class TestRead:
    def test_get_unknown_id(self, service: ChangeRequestService) -> None:
        with pytest.raises(NotFoundError):
            service.get(uuid4())

    def test_search_filters_and_paginates(
        self, service: ChangeRequestService, clock: FixedClock
    ) -> None:
        older = submit(service, rule(port=443))
        clock.advance(minutes=1)
        newer = submit(service, rule(port=8443))
        clock.advance(minutes=1)
        invalid = submit(service, rule(peer="0.0.0.0/0", port=22))

        page = service.search(limit=2)
        assert page.total == 3
        assert page.items == (invalid, newer)
        assert service.search(limit=2, offset=2).items == (older,)
        assert service.search(status=S.INVALID).items == (invalid,)
        assert service.search(kind="dns_record").total == 0

    def test_search_by_requester(self, service: ChangeRequestService) -> None:
        mine = submit(service)
        theirs = service.submit(
            CAROL,
            action=ChangeAction.CREATE,
            target=rule(port=8443),
            justification="Carol needs this one for reporting",
        )

        assert service.search(requester="alice").items == (mine,)
        assert service.search(requester="carol").items == (theirs,)
        assert service.search(requester="nobody").total == 0


class TestDecision:
    def test_an_approver_approves_a_planned_change(
        self, service: ChangeRequestService, uow: InMemoryUnitOfWork
    ) -> None:
        cr = planned(service, uow)
        approved = service.approve(BOB, cr.id, comment="Looks good")

        assert approved.status is S.APPROVED
        assert approved.approver == "bob"
        assert approved.history[-1].reason == "Looks good"

    def test_a_requester_cannot_approve(
        self, service: ChangeRequestService, uow: InMemoryUnitOfWork
    ) -> None:
        cr = planned(service, uow)
        with pytest.raises(PermissionDeniedError, match="approver"):
            service.approve(CAROL, cr.id)

    def test_four_eyes_principle_still_applies_to_approvers(
        self, service: ChangeRequestService, uow: InMemoryUnitOfWork
    ) -> None:
        cr = planned(service, uow)
        both_roles = type(ALICE)("alice", BOB.roles | ALICE.roles)
        with pytest.raises(SegregationOfDutiesError):
            service.approve(both_roles, cr.id)

    def test_a_change_must_be_planned_before_approval(
        self, service: ChangeRequestService, uow: InMemoryUnitOfWork
    ) -> None:
        cr = submit(service)
        with pytest.raises(InvalidTransitionError):
            service.approve(BOB, cr.id)
        stored = uow.change_requests.get(cr.id)
        assert stored is not None and stored.status is S.VALIDATED

    def test_reject_with_a_reason(
        self, service: ChangeRequestService, uow: InMemoryUnitOfWork
    ) -> None:
        cr = planned(service, uow)
        rejected = service.reject(BOB, cr.id, reason="Use the shared ingress instead")

        assert rejected.status is S.REJECTED
        assert rejected.history[-1].reason == "Use the shared ingress instead"

    def test_only_approvers_reject(
        self, service: ChangeRequestService, uow: InMemoryUnitOfWork
    ) -> None:
        cr = planned(service, uow)
        with pytest.raises(PermissionDeniedError):
            service.reject(NOBODY, cr.id, reason="No")


class TestCancel:
    def test_the_requester_cancels_their_own_change(self, service: ChangeRequestService) -> None:
        cr = submit(service)
        assert service.cancel(ALICE, cr.id, reason="Not needed").status is S.CANCELLED

    def test_an_approver_cancels_any_change(self, service: ChangeRequestService) -> None:
        cr = submit(service)
        assert service.cancel(BOB, cr.id, reason="Freeze period").status is S.CANCELLED

    def test_someone_else_cannot_cancel(self, service: ChangeRequestService) -> None:
        cr = submit(service)
        with pytest.raises(PermissionDeniedError):
            service.cancel(CAROL, cr.id, reason="Mine now")

    def test_a_cancelled_change_frees_the_resource(self, service: ChangeRequestService) -> None:
        cr = submit(service)
        service.cancel(ALICE, cr.id, reason="Wrong port")
        assert submit(service).status is S.VALIDATED
