"""The workflow driving the real activities and use cases, on in-memory adapters."""

import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from netops.application.change_requests import ChangeRequestService
from netops.application.execution import ChangeExecutionService
from netops.domain.change_request.policy import ChangePolicy
from netops.domain.change_request.target import ChangeAction
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.infrastructure.provisioning.fake import FakeNetworkProvisioner
from netops.workflows.activities import ChangeActivities
from netops.workflows.network_change import (
    NetworkChangeInput,
    NetworkChangeWorkflow,
    workflow_id,
)
from tests.fakes import (
    ALICE,
    BOB,
    FakeOrchestrator,
    FixedClock,
    InMemoryUnitOfWork,
    RecordingNotifier,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_full_change_from_submission_to_completion(env: WorkflowEnvironment) -> None:
    uow, clock, network = InMemoryUnitOfWork(), FixedClock(), FakeNetworkProvisioner()
    requests = ChangeRequestService(
        uow=uow, clock=clock, policy=ChangePolicy(), orchestrator=FakeOrchestrator()
    )
    execution = ChangeExecutionService(
        uow=uow, clock=clock, provisioner=network, notifier=RecordingNotifier()
    )
    record = DnsRecord(
        zone="internal.example.com", name="billing", type=DnsRecordType.A, value="10.20.0.10"
    )
    cr = requests.submit(
        ALICE, action=ChangeAction.CREATE, target=record, justification="New billing endpoint"
    )
    task_queue = f"real-{uuid.uuid4()}"

    with ThreadPoolExecutor(max_workers=4) as executor:
        async with Worker(
            env.client,
            task_queue=task_queue,
            workflows=[NetworkChangeWorkflow],
            activities=ChangeActivities(execution).all(),
            activity_executor=executor,
        ):
            handle = await env.client.start_workflow(
                NetworkChangeWorkflow.run,
                NetworkChangeInput(str(cr.id)),
                id=workflow_id(str(cr.id)),
                task_queue=task_queue,
            )
            for _ in range(100):
                if (
                    await handle.query(NetworkChangeWorkflow.progress)
                ).stage == "awaiting_decision":
                    break

            planned = requests.get(cr.id)
            assert planned.status == "planned"
            assert planned.plan is not None and 'resource "aws_route53_record"' in planned.plan

            requests.approve(BOB, cr.id, comment="Reviewed the plan")  # database first (ADR-0006)
            await handle.signal(NetworkChangeWorkflow.decision_recorded)

            assert await handle.result() == "completed"

    done = requests.get(cr.id)
    assert [h.to_status.value for h in done.history] == [
        "submitted",
        "validated",
        "planned",
        "approved",
        "applying",
        "verifying",
        "completed",
    ]
    assert ("dns_record", "billing.internal.example.com", "A") in network.resources


@pytest.mark.parametrize(
    ("marker", "outcome", "network_after"),
    [
        ("[simulate:flaky-apply]", "completed", 1),
        ("[simulate:apply-failure]", "rolled_back", 0),
        ("[simulate:verify-failure]", "rolled_back", 0),
        ("[simulate:rollback-failure]", "rollback_failed", 1),
    ],
)
async def test_failures_end_to_end(
    env: WorkflowEnvironment, marker: str, outcome: str, network_after: int
) -> None:
    uow, clock, network = InMemoryUnitOfWork(), FixedClock(), FakeNetworkProvisioner()
    notifier = RecordingNotifier()
    requests = ChangeRequestService(
        uow=uow, clock=clock, policy=ChangePolicy(), orchestrator=FakeOrchestrator()
    )
    execution = ChangeExecutionService(uow=uow, clock=clock, provisioner=network, notifier=notifier)
    record = DnsRecord(
        zone="internal.example.com", name="api", type=DnsRecordType.A, value="10.20.0.11"
    )
    cr = requests.submit(
        ALICE, action=ChangeAction.CREATE, target=record, justification=f"Demo {marker}"
    )
    task_queue = f"real-{uuid.uuid4()}"

    with ThreadPoolExecutor(max_workers=4) as executor:
        async with Worker(
            env.client,
            task_queue=task_queue,
            workflows=[NetworkChangeWorkflow],
            activities=ChangeActivities(execution).all(),
            activity_executor=executor,
        ):
            handle = await env.client.start_workflow(
                NetworkChangeWorkflow.run,
                NetworkChangeInput(str(cr.id)),
                id=workflow_id(str(cr.id)),
                task_queue=task_queue,
            )
            for _ in range(100):
                if (
                    await handle.query(NetworkChangeWorkflow.progress)
                ).stage == "awaiting_decision":
                    break
            requests.approve(BOB, cr.id)
            await handle.signal(NetworkChangeWorkflow.decision_recorded)

            assert await handle.result() == outcome

    assert requests.get(cr.id).status == outcome
    assert len(network.resources) == network_after
    assert len(notifier.sent) == 1
