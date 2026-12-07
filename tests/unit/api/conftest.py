from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from netops.api.app import create_app
from netops.application.change_requests import ChangeRequestService
from netops.domain.change_request.policy import ChangePolicy
from tests.fakes import FakeAuthenticator, FakeOrchestrator, FixedClock, InMemoryUnitOfWork

FIREWALL: dict[str, Any] = {
    "kind": "firewall_rule",
    "security_group": "payments-api",
    "direction": "ingress",
    "protocol": "tcp",
    "ports": "443",
    "peer": "10.20.0.0/16",
}


class State:
    ready = True


@pytest.fixture
def uow() -> InMemoryUnitOfWork:
    return InMemoryUnitOfWork()


@pytest.fixture
def state() -> State:
    return State()


@pytest.fixture
def orchestrator() -> FakeOrchestrator:
    return FakeOrchestrator()


@pytest.fixture
def client(uow: InMemoryUnitOfWork, state: State, orchestrator: FakeOrchestrator) -> TestClient:
    service = ChangeRequestService(
        uow=uow, clock=FixedClock(), policy=ChangePolicy(), orchestrator=orchestrator
    )
    app = create_app(
        service=service, authenticator=FakeAuthenticator(), readiness=lambda: state.ready
    )
    return TestClient(app)


def as_user(name: str) -> dict[str, str]:
    return {"X-API-Key": f"{name}-key"}


@pytest.fixture
def submit(client: TestClient) -> Callable[..., Any]:
    def _submit(target: dict[str, Any] | None = None, user: str = "alice") -> Any:
        return client.post(
            "/api/v1/change-requests",
            json={
                "action": "create",
                "justification": "Billing needs the payments API",
                "target": target or FIREWALL,
            },
            headers=as_user(user),
        )

    return _submit
