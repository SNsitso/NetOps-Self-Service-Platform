"""Activities sort errors into retryable and non-retryable for Temporal."""

from uuid import uuid4

import pytest
from temporalio.exceptions import ApplicationError

from netops.application.change_requests import ChangeRequestService
from netops.application.errors import InventoryError
from netops.application.execution import ChangeExecutionService
from netops.application.ports import NetworkInventory
from netops.domain.change_request.policy import ChangePolicy
from netops.domain.change_request.target import ChangeAction
from netops.domain.load_balancer.backend import LbBackend
from netops.infrastructure.provisioning.fake import FakeNetworkProvisioner
from netops.workflows.activities import ChangeActivities, RefusalRequest, RollbackRequest
from tests.fakes import (
    ALICE,
    BOB,
    FakeOrchestrator,
    FixedClock,
    InMemoryInventory,
    InMemoryUnitOfWork,
    RecordingNotifier,
)


def setup(
    justification: str = "Scale out billing", inventory: NetworkInventory | None = None
) -> tuple[ChangeActivities, str]:
    uow = InMemoryUnitOfWork()
    requests = ChangeRequestService(
        uow=uow, clock=FixedClock(), policy=ChangePolicy(), orchestrator=FakeOrchestrator()
    )
    execution = ChangeExecutionService(
        uow=uow,
        clock=FixedClock(),
        provisioner=FakeNetworkProvisioner(),
        notifier=RecordingNotifier(),
        inventory=inventory,
    )
    cr = requests.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=LbBackend.of("billing-tg", "10.0.0.5", 80),
        justification=justification,
    )
    activities = ChangeActivities(execution)
    if inventory is None:
        activities.plan_change(str(cr.id))
        requests.approve(BOB, cr.id)
    return activities, str(cr.id)


def test_business_errors_are_not_retried() -> None:
    activities, _ = setup()
    with pytest.raises(ApplicationError) as error:
        activities.complete_change(str(uuid4()))
    assert error.value.non_retryable
    assert error.value.type == "NotFoundError"


def test_invalid_transitions_are_not_retried() -> None:
    activities, cr_id = setup()
    with pytest.raises(ApplicationError) as error:
        activities.complete_change(cr_id)  # not applied yet
    assert error.value.non_retryable
    assert error.value.type == "InvalidTransitionError"


def test_a_permanent_provisioning_error_is_not_retried() -> None:
    activities, cr_id = setup("Scale out billing [simulate:apply-failure]")
    with pytest.raises(ApplicationError) as error:
        activities.apply_change(cr_id)
    assert error.value.non_retryable
    assert "already exists" in str(error.value)


def test_a_transient_provisioning_error_is_retried() -> None:
    activities, cr_id = setup("Scale out billing [simulate:flaky-apply]")
    with pytest.raises(ApplicationError) as error:
        activities.apply_change(cr_id)
    assert not error.value.non_retryable


def test_a_failed_verification_is_a_retryable_error() -> None:
    activities, cr_id = setup("Scale out billing [simulate:verify-failure]")
    activities.apply_change(cr_id)
    with pytest.raises(ApplicationError) as error:
        activities.verify_change(cr_id)
    assert error.value.type == "VerificationFailed"
    assert not error.value.non_retryable


def test_the_full_happy_path_through_the_activities() -> None:
    activities, cr_id = setup()
    assert activities.resolve_decision(cr_id) == "approved"
    assert activities.expire_if_undecided(cr_id) == "approved"
    activities.apply_change(cr_id)
    activities.verify_change(cr_id)
    activities.complete_change(cr_id)
    activities.record_in_inventory(cr_id)
    activities.notify_requester(cr_id)


def test_rollback_activities() -> None:
    activities, cr_id = setup("Scale out billing [simulate:rollback-failure]")
    activities.apply_change(cr_id)
    with pytest.raises(ApplicationError):
        activities.rollback_change(RollbackRequest(cr_id, "verifying failed"))
    activities.mark_rollback_failed(RollbackRequest(cr_id, "rollback failed: lock held"))


def test_refuse_change_records_the_refusal() -> None:
    uow = InMemoryUnitOfWork()
    requests = ChangeRequestService(
        uow=uow, clock=FixedClock(), policy=ChangePolicy(), orchestrator=FakeOrchestrator()
    )
    execution = ChangeExecutionService(
        uow=uow,
        clock=FixedClock(),
        provisioner=FakeNetworkProvisioner(),
        notifier=RecordingNotifier(),
    )
    cr = requests.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=LbBackend.of("billing-tg", "10.0.0.5", 80),
        justification="Scale out billing",
    )
    activities = ChangeActivities(execution)

    activities.refuse_change(RefusalRequest(str(cr.id), "This change cannot be planned"))

    assert requests.get(cr.id).status.value == "rejected"
    assert activities.refuse_change in activities.all()


class NetBoxDown(InMemoryInventory):
    def address(self, address: object) -> None:
        raise InventoryError("NetBox did not answer in time", transient=True)


def test_an_inventory_refusal_is_not_retried() -> None:
    activities, cr_id = setup(inventory=InMemoryInventory("10.0.0.0/16"))  # 10.0.0.5 unknown
    with pytest.raises(ApplicationError) as error:
        activities.plan_change(cr_id)
    assert error.value.non_retryable
    assert error.value.type == "InventoryError"
    assert "INV-004" in str(error.value)


def test_an_unreachable_inventory_is_retried() -> None:
    activities, cr_id = setup(inventory=NetBoxDown())
    with pytest.raises(ApplicationError) as error:
        activities.plan_change(cr_id)
    assert not error.value.non_retryable
