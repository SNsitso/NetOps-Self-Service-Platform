"""Use cases that carry out a change, with in-memory adapters."""

from uuid import uuid4

import pytest

from netops.application.change_requests import ChangeRequestService
from netops.application.errors import InventoryError, NotFoundError, ProvisioningError
from netops.application.execution import ChangeExecutionService
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.policy import ChangePolicy
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction
from netops.domain.errors import InvalidTransitionError
from netops.domain.load_balancer.backend import LbBackend
from netops.infrastructure.provisioning.fake import FakeNetworkProvisioner
from tests.fakes import (
    ALICE,
    BOB,
    FakeOrchestrator,
    FixedClock,
    InMemoryInventory,
    InMemoryUnitOfWork,
    RecordingNotifier,
)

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
    return ChangeRequestService(
        uow=uow, clock=FixedClock(), policy=ChangePolicy(), orchestrator=FakeOrchestrator()
    )


@pytest.fixture
def execution(uow: InMemoryUnitOfWork, network: FakeNetworkProvisioner) -> ChangeExecutionService:
    return ChangeExecutionService(
        uow=uow, clock=FixedClock(), provisioner=network, notifier=RecordingNotifier()
    )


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


def test_a_change_the_network_cannot_plan_is_rejected_by_the_system(
    execution: ChangeExecutionService, requests: ChangeRequestService, cr: ChangeRequest
) -> None:
    execution.refuse_plan(cr.id, reason="The network refused to plan this change: no such group")
    execution.refuse_plan(cr.id, reason="again")  # a retry of the activity changes nothing

    stored = requests.get(cr.id)
    assert stored.status is S.REJECTED
    assert stored.history[-1].actor == "system"
    assert stored.history[-1].reason == "The network refused to plan this change: no such group"


def test_a_cancelled_change_is_not_refused(
    execution: ChangeExecutionService, requests: ChangeRequestService, cr: ChangeRequest
) -> None:
    requests.cancel(ALICE, cr.id, reason="Not needed")
    execution.refuse_plan(cr.id, reason="The network refused to plan this change: boom")
    assert requests.get(cr.id).status is S.CANCELLED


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


def approved(
    execution: ChangeExecutionService, requests: ChangeRequestService, cr: ChangeRequest
) -> None:
    execution.plan(cr.id)
    requests.approve(BOB, cr.id)


class TestIdempotence:
    """Temporal runs activities at least once: every step must survive running twice."""

    def test_planning_twice_keeps_the_first_plan(
        self, execution: ChangeExecutionService, requests: ChangeRequestService, cr: ChangeRequest
    ) -> None:
        first = execution.plan(cr.id)
        assert execution.plan(cr.id) == first
        assert [h.to_status for h in requests.get(cr.id).history].count(S.PLANNED) == 1

    def test_an_interrupted_apply_runs_again(
        self,
        execution: ChangeExecutionService,
        requests: ChangeRequestService,
        network: FakeNetworkProvisioner,
        cr: ChangeRequest,
    ) -> None:
        approved(execution, requests, cr)
        execution.apply(cr.id)
        network.resources.clear()  # the worker died before Terraform finished

        execution.apply(cr.id)  # retry

        assert len(network.resources) == 1
        assert [h.to_status for h in requests.get(cr.id).history].count(S.APPLYING) == 1

    def test_every_later_step_can_run_twice(
        self, execution: ChangeExecutionService, requests: ChangeRequestService, cr: ChangeRequest
    ) -> None:
        approved(execution, requests, cr)
        execution.apply(cr.id)
        assert execution.verify(cr.id) and execution.verify(cr.id)
        execution.complete(cr.id)
        execution.complete(cr.id)

        assert len(requests.get(cr.id).history) == 7


class TestRollback:
    def test_rollback_restores_the_network(
        self,
        execution: ChangeExecutionService,
        requests: ChangeRequestService,
        network: FakeNetworkProvisioner,
        cr: ChangeRequest,
    ) -> None:
        approved(execution, requests, cr)
        execution.apply(cr.id)

        execution.rollback(cr.id, reason="verifying failed: unreachable")
        execution.rollback(cr.id, reason="retry")  # idempotent

        stored = requests.get(cr.id)
        assert stored.status is S.ROLLED_BACK
        assert stored.history[-2].reason == "verifying failed: unreachable"
        assert network.resources == set()

    def test_a_failed_rollback_is_recorded(
        self, execution: ChangeExecutionService, requests: ChangeRequestService, cr: ChangeRequest
    ) -> None:
        approved(execution, requests, cr)
        execution.apply(cr.id)
        # The rollback failed before it could be recorded: the attempt is recorded now.
        execution.mark_rollback_failed(cr.id, reason="rollback failed: database down")

        statuses = [h.to_status for h in requests.get(cr.id).history]
        assert statuses[-2:] == [S.ROLLING_BACK, S.ROLLBACK_FAILED]

    def test_marking_a_failed_rollback_twice(
        self, execution: ChangeExecutionService, requests: ChangeRequestService, cr: ChangeRequest
    ) -> None:
        approved(execution, requests, cr)
        execution.apply(cr.id)
        execution.mark_rollback_failed(cr.id, reason="lock held")
        execution.mark_rollback_failed(cr.id, reason="lock held")
        assert requests.get(cr.id).status is S.ROLLBACK_FAILED


@pytest.mark.parametrize(
    ("finish", "expected"),
    [
        ("complete", "is live"),
        ("rollback", "was rolled back: verifying failed: unreachable"),
        ("rollback_failed", "could not be rolled back"),
        ("reject", "was rejected: Use the shared LB"),
        ("expire", "expired: nobody approved it in time"),
        ("cancel", "is now cancelled"),
    ],
)
def test_the_requester_is_told_how_the_change_ended(
    uow: InMemoryUnitOfWork,
    requests: ChangeRequestService,
    cr: ChangeRequest,
    finish: str,
    expected: str,
) -> None:
    notifier = RecordingNotifier()
    execution = ChangeExecutionService(
        uow=uow, clock=FixedClock(), provisioner=FakeNetworkProvisioner(), notifier=notifier
    )
    execution.plan(cr.id)
    if finish in {"complete", "rollback", "rollback_failed"}:
        requests.approve(BOB, cr.id)
        execution.apply(cr.id)
    match finish:
        case "complete":
            execution.verify(cr.id)
            execution.complete(cr.id)
        case "rollback":
            execution.rollback(cr.id, reason="verifying failed: unreachable")
        case "rollback_failed":
            execution.mark_rollback_failed(cr.id, reason="lock held")
        case "reject":
            requests.reject(BOB, cr.id, reason="Use the shared LB")
        case "expire":
            execution.expire_if_undecided(cr.id)
        case "cancel":
            requests.cancel(ALICE, cr.id, reason="not needed")

    execution.notify(cr.id)

    [(to, message)] = notifier.sent
    assert to == "alice"
    assert message.startswith("Your change (create lb backend)")
    assert expected in message


def test_a_rollback_that_failed_mid_way_is_recorded_from_rolling_back(
    execution: ChangeExecutionService, requests: ChangeRequestService
) -> None:
    cr = requests.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=LbBackend.of("billing-tg", "10.0.0.9", 80),
        justification="Demo [simulate:rollback-failure]",
    )
    approved(execution, requests, cr)
    execution.apply(cr.id)
    with pytest.raises(ProvisioningError):
        execution.rollback(cr.id, reason="verifying failed")

    execution.mark_rollback_failed(cr.id, reason="rollback failed: lock held")

    statuses = [h.to_status for h in requests.get(cr.id).history]
    assert statuses[-2:] == [S.ROLLING_BACK, S.ROLLBACK_FAILED]
    assert statuses.count(S.ROLLING_BACK) == 1


class TestInventory:
    """With a source of truth configured (ADR-0011)."""

    @pytest.fixture
    def netbox(self) -> InMemoryInventory:
        inventory = InMemoryInventory("10.0.0.0/16")
        inventory.add("10.0.0.5")
        return inventory

    @pytest.fixture
    def execution(
        self,
        uow: InMemoryUnitOfWork,
        network: FakeNetworkProvisioner,
        netbox: InMemoryInventory,
    ) -> ChangeExecutionService:
        return ChangeExecutionService(
            uow=uow,
            clock=FixedClock(),
            provisioner=network,
            notifier=RecordingNotifier(),
            inventory=netbox,
        )

    def test_a_change_the_inventory_refuses_is_never_planned(
        self, execution: ChangeExecutionService, requests: ChangeRequestService
    ) -> None:
        cr = requests.submit(
            ALICE,
            action=ChangeAction.CREATE,
            target=LbBackend.of("billing-tg", "10.0.0.99", 8080),
            justification="Unknown host",
        )
        with pytest.raises(InventoryError, match="INV-004") as refused:
            execution.plan(cr.id)
        assert refused.value.transient is False
        assert requests.get(cr.id).status is S.VALIDATED  # the workflow then refuses it

    def test_a_completed_change_is_recorded(
        self,
        execution: ChangeExecutionService,
        requests: ChangeRequestService,
        cr: ChangeRequest,
        netbox: InMemoryInventory,
    ) -> None:
        execution.record_in_inventory(cr.id)
        assert netbox.journal == []  # not completed yet: nothing to record

        approved(execution, requests, cr)
        execution.apply(cr.id)
        execution.verify(cr.id)
        execution.complete(cr.id)
        execution.record_in_inventory(cr.id)

        [(address, note)] = netbox.journal
        assert str(address) == "10.0.0.5"
        assert "added to target group billing-tg" in note


def test_without_an_inventory_nothing_is_checked_or_recorded(
    execution: ChangeExecutionService, requests: ChangeRequestService
) -> None:
    cr = requests.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=LbBackend.of("billing-tg", "192.168.1.1", 8080),
        justification="No NetBox here",
    )
    assert "Plan" in execution.plan(cr.id)
    execution.record_in_inventory(cr.id)  # no-op
