"""Use cases that carry out a change, with in-memory adapters."""

from uuid import uuid4

import pytest

from netops.application.change_requests import ChangeRequestService
from netops.application.errors import NotFoundError
from netops.application.execution import ChangeExecutionService
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.policy import ChangePolicy
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction
from netops.domain.errors import InvalidTransitionError
from netops.domain.load_balancer.backend import LbBackend
from netops.infrastructure.provisioning.fake import FakeNetworkProvisioner
from tests.fakes import ALICE, BOB, FixedClock, InMemoryUnitOfWork

S = ChangeRequestStatus
BACKEND = LbBackend.of("billing-tg", "10.0.0.5", 8080)


@pytest.fixture
def uow() -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork()


@pytest.fixture
def network() -> FakeNetworkProvisioner:
    return FakeNetworkProvisioner()


@pytest.fixture
def requests(uow: InMemoryUnitOfWork) -> ChangeRequestService:
    return ChangeRequestService(uow=uow, clock=FixedClock(), policy=ChangePolicy())


@pytest.fixture
def execution(uow: InMemoryUnitOfWork, network: FakeNetworkProvisioner) -> ChangeExecutionService:
    return ChangeExecutionService(uow=uow, clock=FixedClock(), provisioner=network)


@pytest.fixture
def cr(requests: ChangeRequestService) -> ChangeRequest:
    return requests.submit(
        ALICE, action=ChangeAction.CREATE, target=BACKEND, justification="Scale out billing"
    )


def test_plan_stores_the_plan_for_the_approver(
    execution: ChangeExecutionService, requests: ChangeRequestService, cr: ChangeRequest
) -> None:
    plan = execution.plan(cr.id)

    stored = requests.get(cr.id)
    assert stored.status is S.PLANNED
    assert stored.plan == plan
    assert "Plan: 1 to add" in plan


def test_the_decision_comes_from_the_database(
    execution: ChangeExecutionService, requests: ChangeRequestService, cr: ChangeRequest
) -> None:
    execution.plan(cr.id)
    assert execution.decision(cr.id) is S.PLANNED

    requests.approve(BOB, cr.id)
    assert execution.decision(cr.id) is S.APPROVED


def test_apply_verify_complete(
    execution: ChangeExecutionService,
    requests: ChangeRequestService,
    network: FakeNetworkProvisioner,
    cr: ChangeRequest,
) -> None:
    execution.plan(cr.id)
    requests.approve(BOB, cr.id)

    execution.apply(cr.id)
    assert requests.get(cr.id).status is S.APPLYING
    assert execution.verify(cr.id) is True
    assert requests.get(cr.id).status is S.VERIFYING
    execution.complete(cr.id)

    assert requests.get(cr.id).status is S.COMPLETED
    assert network.resources == {("lb_backend", "billing-tg", "10.0.0.5", "8080")}


def test_nothing_is_applied_without_approval(
    execution: ChangeExecutionService, network: FakeNetworkProvisioner, cr: ChangeRequest
) -> None:
    execution.plan(cr.id)
    with pytest.raises(InvalidTransitionError):
        execution.apply(cr.id)
    assert network.resources == set()


def test_unknown_change_request(execution: ChangeExecutionService) -> None:
    with pytest.raises(NotFoundError):
        execution.plan(uuid4())
    with pytest.raises(NotFoundError):
        execution.complete(uuid4())


def test_an_undecided_change_expires_at_the_deadline(
    execution: ChangeExecutionService, requests: ChangeRequestService, cr: ChangeRequest
) -> None:
    execution.plan(cr.id)

    assert execution.expire_if_undecided(cr.id) is S.EXPIRED
    assert requests.get(cr.id).history[-1].reason == "approval timed out"


@pytest.mark.parametrize("decide", ["approve", "reject"])
def test_a_decision_taken_before_the_deadline_stands(
    execution: ChangeExecutionService,
    requests: ChangeRequestService,
    cr: ChangeRequest,
    decide: str,
) -> None:
    execution.plan(cr.id)
    if decide == "approve":
        requests.approve(BOB, cr.id)
    else:
        requests.reject(BOB, cr.id, reason="Not now")

    status = execution.expire_if_undecided(cr.id)

    assert status is requests.get(cr.id).status
    assert status in {S.APPROVED, S.REJECTED}


def test_expiring_an_unknown_change_request(execution: ChangeExecutionService) -> None:
    with pytest.raises(NotFoundError):
        execution.expire_if_undecided(uuid4())


def test_an_approval_after_the_deadline_is_refused(
    execution: ChangeExecutionService, requests: ChangeRequestService, cr: ChangeRequest
) -> None:
    execution.plan(cr.id)
    execution.expire_if_undecided(cr.id)

    with pytest.raises(InvalidTransitionError):
        requests.approve(BOB, cr.id)
