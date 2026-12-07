"""The change request use cases start and wake up workflows, and survive their absence."""

import logging
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from netops.application.change_requests import ChangeRequestService
from netops.application.errors import NotFoundError, UnavailableError
from netops.application.execution import ChangeExecutionService
from netops.application.orchestration import WorkflowProgress
from netops.domain.change_request.policy import ChangePolicy
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction
from netops.domain.load_balancer.backend import LbBackend
from netops.infrastructure.provisioning.fake import FakeNetworkProvisioner
from tests.fakes import (
    ALICE,
    BOB,
    FakeOrchestrator,
    FixedClock,
    InMemoryUnitOfWork,
    RecordingNotifier,
)

S = ChangeRequestStatus


@pytest.fixture
def uow() -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork()


@pytest.fixture
def orchestrator() -> FakeOrchestrator:
    return FakeOrchestrator()


@pytest.fixture
def service(uow: InMemoryUnitOfWork, orchestrator: FakeOrchestrator) -> ChangeRequestService:
    return ChangeRequestService(
        uow=uow, clock=FixedClock(), policy=ChangePolicy(), orchestrator=orchestrator
    )


@pytest.fixture
def execution(uow: InMemoryUnitOfWork) -> ChangeExecutionService:
    return ChangeExecutionService(
        uow=uow,
        clock=FixedClock(),
        provisioner=FakeNetworkProvisioner(),
        notifier=RecordingNotifier(),
    )


def submit(service: ChangeRequestService, address: str = "10.0.0.5") -> object:
    return service.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=LbBackend.of("billing-tg", address, 80),
        justification="Scale out billing",
    )


def test_a_validated_change_starts_its_workflow(
    service: ChangeRequestService, orchestrator: FakeOrchestrator
) -> None:
    cr = service.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=LbBackend.of("billing-tg", "10.0.0.5", 80),
        justification="Scale out billing",
    )
    assert orchestrator.started == [cr.id]


def test_a_refused_change_starts_nothing(
    service: ChangeRequestService, orchestrator: FakeOrchestrator
) -> None:
    submit(service, address="8.8.8.8")  # LB-001: public backend
    assert orchestrator.started == []


def test_the_workflow_engine_being_down_never_loses_a_change(
    service: ChangeRequestService,
    orchestrator: FakeOrchestrator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    orchestrator.down = True
    with caplog.at_level(logging.ERROR):
        cr = service.submit(
            ALICE,
            action=ChangeAction.CREATE,
            target=LbBackend.of("billing-tg", "10.0.0.5", 80),
            justification="Scale out billing",
        )
    assert service.get(cr.id).status is S.VALIDATED
    assert "could not start the workflow" in caplog.text

    orchestrator.down = False
    assert service.resume_pending() == 1
    assert service.resume_pending() == 1  # safe to re-run
    assert orchestrator.started == [cr.id]


def test_every_decision_wakes_the_workflow_up(
    service: ChangeRequestService,
    orchestrator: FakeOrchestrator,
    execution: ChangeExecutionService,
) -> None:
    approved = service.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=LbBackend.of("billing-tg", "10.0.0.5", 80),
        justification="Scale out billing",
    )
    rejected = service.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=LbBackend.of("billing-tg", "10.0.0.6", 80),
        justification="Scale out billing",
    )
    cancelled = service.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=LbBackend.of("billing-tg", "10.0.0.7", 80),
        justification="Scale out billing",
    )
    execution.plan(approved.id)
    execution.plan(rejected.id)

    service.approve(BOB, approved.id)
    service.reject(BOB, rejected.id, reason="no")
    service.cancel(ALICE, cancelled.id, reason="not needed")

    assert orchestrator.signalled == [approved.id, rejected.id, cancelled.id]


def test_a_lost_signal_does_not_undo_the_decision(
    service: ChangeRequestService,
    orchestrator: FakeOrchestrator,
    execution: ChangeExecutionService,
) -> None:
    cr = service.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=LbBackend.of("billing-tg", "10.0.0.5", 80),
        justification="Scale out billing",
    )
    execution.plan(cr.id)
    orchestrator.down = True

    assert service.approve(BOB, cr.id).status is S.APPROVED
    assert service.get(cr.id).status is S.APPROVED


def test_progress(service: ChangeRequestService, orchestrator: FakeOrchestrator) -> None:
    cr = service.submit(
        ALICE,
        action=ChangeAction.CREATE,
        target=LbBackend.of("billing-tg", "10.0.0.5", 80),
        justification="Scale out billing",
    )
    with pytest.raises(NotFoundError, match="no workflow"):
        service.progress(cr.id)

    expected = WorkflowProgress("awaiting_decision", datetime(2026, 12, 10, tzinfo=UTC))
    orchestrator.progresses[cr.id] = expected
    assert service.progress(cr.id) == expected

    orchestrator.down = True
    with pytest.raises(UnavailableError):
        service.progress(cr.id)
    with pytest.raises(NotFoundError):
        service.progress(uuid4())


class TestCancellationRaces:
    def test_cancelled_while_planning(
        self, service: ChangeRequestService, execution: ChangeExecutionService
    ) -> None:
        cr = service.submit(
            ALICE,
            action=ChangeAction.CREATE,
            target=LbBackend.of("billing-tg", "10.0.0.5", 80),
            justification="Scale out billing",
        )
        service.cancel(ALICE, cr.id, reason="not needed")

        assert execution.plan(cr.id) == ""
        assert service.get(cr.id).status is S.CANCELLED

    def test_cancelled_between_approval_and_apply(
        self, service: ChangeRequestService, execution: ChangeExecutionService
    ) -> None:
        cr = service.submit(
            ALICE,
            action=ChangeAction.CREATE,
            target=LbBackend.of("billing-tg", "10.0.0.5", 80),
            justification="Scale out billing",
        )
        execution.plan(cr.id)
        service.approve(BOB, cr.id)
        service.cancel(BOB, cr.id, reason="change freeze")

        assert execution.apply(cr.id) is False
        assert service.get(cr.id).status is S.CANCELLED
