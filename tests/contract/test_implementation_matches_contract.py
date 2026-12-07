"""The running API exposes exactly what docs/api/openapi.yaml promises."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from netops.api.app import create_app
from netops.application.change_requests import ChangeRequestService
from netops.domain.change_request.policy import ChangePolicy
from tests.fakes import FakeAuthenticator, FakeOrchestrator, FixedClock, InMemoryUnitOfWork

CONTRACT = Path(__file__).parents[2] / "docs" / "api" / "openapi.yaml"
HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


def operations(spec: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {
        (method.upper(), path): op
        for path, item in spec["paths"].items()
        for method, op in item.items()
        if method in HTTP_METHODS
    }


@pytest.fixture(scope="module")
def contract() -> dict[tuple[str, str], dict[str, Any]]:
    return operations(yaml.safe_load(CONTRACT.read_text()))


@pytest.fixture(scope="module")
def implemented() -> dict[tuple[str, str], dict[str, Any]]:
    service = ChangeRequestService(
        uow=InMemoryUnitOfWork(),
        clock=FixedClock(),
        policy=ChangePolicy(),
        orchestrator=FakeOrchestrator(),
    )
    app = create_app(service=service, authenticator=FakeAuthenticator(), readiness=lambda: True)
    return operations(app.openapi())


def test_same_endpoints(
    contract: dict[tuple[str, str], dict[str, Any]],
    implemented: dict[tuple[str, str], dict[str, Any]],
) -> None:
    assert sorted(implemented) == sorted(contract)


def test_same_operation_ids(
    contract: dict[tuple[str, str], dict[str, Any]],
    implemented: dict[tuple[str, str], dict[str, Any]],
) -> None:
    for key, op in contract.items():
        assert implemented[key]["operationId"] == op["operationId"], key


def test_same_status_codes(
    contract: dict[tuple[str, str], dict[str, Any]],
    implemented: dict[tuple[str, str], dict[str, Any]],
) -> None:
    for key, op in contract.items():
        assert sorted(implemented[key]["responses"]) == sorted(op["responses"]), key


def test_same_query_parameters(
    contract: dict[tuple[str, str], dict[str, Any]],
    implemented: dict[tuple[str, str], dict[str, Any]],
) -> None:
    for key, op in contract.items():
        expected = sorted(p["name"] for p in op.get("parameters", []) if p["in"] == "query")
        actual = sorted(
            p["name"] for p in implemented[key].get("parameters", []) if p["in"] == "query"
        )
        assert actual == expected, key
