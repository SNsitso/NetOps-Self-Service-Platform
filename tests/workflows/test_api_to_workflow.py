"""From an HTTP request to a completed network change, through a real Temporal server.

API -> use cases -> TemporalOrchestrator (real client adapter) -> Temporal test server
-> worker -> real activities -> use cases -> in-memory database and fake network.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from netops.api.app import create_app
from netops.application.change_requests import ChangeRequestService
from netops.application.errors import UnavailableError
from netops.application.execution import ChangeExecutionService
from netops.domain.change_request.policy import ChangePolicy
from netops.infrastructure.provisioning.fake import FakeNetworkProvisioner
from netops.infrastructure.temporal import TemporalOrchestrator
from netops.workflows.activities import ChangeActivities
from netops.workflows.network_change import NetworkChangeWorkflow
from tests.fakes import FakeAuthenticator, FixedClock, InMemoryUnitOfWork, RecordingNotifier

pytestmark = pytest.mark.asyncio(loop_scope="session")

URL = "/api/v1/change-requests"
ALICE = {"X-API-Key": "alice-key"}
BOB = {"X-API-Key": "bob-key"}


class Platform:
    def __init__(self, env: WorkflowEnvironment) -> None:
        self.task_queue = f"api-{uuid.uuid4()}"
        self.uow = InMemoryUnitOfWork()
        self.network = FakeNetworkProvisioner()
        self.orchestrator = TemporalOrchestrator(
            address=env.client.service_client.config.target_host,
            namespace=env.client.namespace,
            task_queue=self.task_queue,
            approval_timeout=timedelta(hours=72),
        )
        service = ChangeRequestService(
            uow=self.uow, clock=FixedClock(), policy=ChangePolicy(), orchestrator=self.orchestrator
        )
        self.execution = ChangeExecutionService(
            uow=self.uow,
            clock=FixedClock(),
            provisioner=self.network,
            notifier=RecordingNotifier(),
        )
        self.http = TestClient(
            create_app(service=service, authenticator=FakeAuthenticator(), readiness=lambda: True)
        )


@pytest_asyncio.fixture(loop_scope="session")
async def platform(env: WorkflowEnvironment) -> AsyncIterator[Platform]:
    platform = Platform(env)
    with ThreadPoolExecutor(max_workers=4) as executor:
        async with Worker(
            env.client,
            task_queue=platform.task_queue,
            workflows=[NetworkChangeWorkflow],
            activities=ChangeActivities(platform.execution).all(),
            activity_executor=executor,
        ):
            yield platform
    platform.orchestrator.close()


async def call(function: Any, *args: Any, **kwargs: Any) -> Any:
    """The HTTP client and the adapter are blocking: keep the event loop (and worker) free."""
    return await asyncio.to_thread(function, *args, **kwargs)


async def wait_until(check: Any, what: str) -> None:
    for _ in range(100):
        if await call(check):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


async def test_a_change_goes_from_the_api_to_the_network(platform: Platform) -> None:
    body = {
        "action": "create",
        "justification": "New internal endpoint for billing",
        "target": {
            "kind": "dns_record",
            "zone": "internal.example.com",
            "name": "billing",
            "type": "A",
            "value": "10.20.0.10",
        },
    }
    created = await call(platform.http.post, URL, json=body, headers=ALICE)
    assert created.status_code == 201
    cr_url = f"{URL}/{created.json()['id']}"

    def awaiting_decision() -> bool:
        response = platform.http.get(f"{cr_url}/progress", headers=BOB)
        return response.status_code == 200 and response.json()["stage"] == "awaiting_decision"

    await wait_until(awaiting_decision, "the plan")
    progress = (await call(platform.http.get, f"{cr_url}/progress", headers=BOB)).json()
    assert progress["approval_deadline"] is not None
    planned = (await call(platform.http.get, cr_url, headers=BOB)).json()
    assert 'resource "aws_route53_record"' in planned["plan"]

    approved = await call(platform.http.post, f"{cr_url}/approve", headers=BOB)
    assert approved.status_code == 200

    def completed() -> bool:
        status: str = platform.http.get(cr_url, headers=BOB).json()["status"]
        return status == "completed"

    await wait_until(completed, "completion")
    final = (await call(platform.http.get, f"{cr_url}/progress", headers=BOB)).json()
    assert final["stage"] == "done"
    assert ("dns_record", "billing.internal.example.com", "A") in platform.network.resources


async def test_a_refused_change_has_no_workflow(platform: Platform) -> None:
    body = {
        "action": "create",
        "justification": "Public backend",
        "target": {"kind": "lb_backend", "target_group": "tg", "address": "8.8.8.8", "port": 80},
    }
    refused = await call(platform.http.post, URL, json=body, headers=ALICE)
    assert refused.status_code == 422
    cr_id = refused.json()["change_request_id"]

    response = await call(platform.http.get, f"{URL}/{cr_id}/progress", headers=BOB)
    assert response.status_code == 404


@pytest.fixture
def unreachable() -> Iterator[TemporalOrchestrator]:
    orchestrator = TemporalOrchestrator(
        address="127.0.0.1:1",
        namespace="default",
        task_queue="nowhere",
        approval_timeout=timedelta(hours=1),
    )
    yield orchestrator
    orchestrator.close()


def test_an_unreachable_workflow_engine_is_reported_as_unavailable(
    unreachable: TemporalOrchestrator,
) -> None:
    with pytest.raises(UnavailableError):
        unreachable.start(uuid.uuid4())
    with pytest.raises(UnavailableError):
        unreachable.progress(uuid.uuid4())
