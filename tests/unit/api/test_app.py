"""Application-level routes: the front door and the API documentation switch."""

from fastapi.testclient import TestClient

from netops.api.app import create_app
from netops.application.change_requests import ChangeRequestService
from netops.domain.change_request.policy import ChangePolicy
from tests.fakes import FakeAuthenticator, FakeOrchestrator, FixedClock, InMemoryUnitOfWork


def app_client(*, docs: bool) -> TestClient:
    service = ChangeRequestService(
        uow=InMemoryUnitOfWork(),
        clock=FixedClock(),
        policy=ChangePolicy(),
        orchestrator=FakeOrchestrator(),
    )
    app = create_app(
        service=service, authenticator=FakeAuthenticator(), readiness=lambda: True, docs=docs
    )
    return TestClient(app, follow_redirects=False)


def test_the_root_opens_the_portal() -> None:
    response = app_client(docs=True).get("/")
    assert response.status_code == 307
    assert response.headers["location"] == "/portal"


def test_the_api_documentation_is_served_when_enabled() -> None:
    client = app_client(docs=True)
    for path in ["/docs", "/redoc", "/openapi.json"]:
        assert client.get(path).status_code == 200, path


def test_the_api_documentation_can_be_switched_off() -> None:
    client = app_client(docs=False)
    for path in ["/docs", "/redoc", "/openapi.json"]:
        assert client.get(path).status_code == 404, path
    assert client.get("/health/live").status_code == 200
    assert client.get("/").status_code == 307  # the portal stays reachable
