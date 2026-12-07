"""The whole stack: HTTP -> FastAPI -> use cases -> PostgreSQL, wired like production."""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from testcontainers.community.postgres import PostgresContainer

from netops import bootstrap
from netops.application.identity import Role
from netops.bootstrap import Database, build_api_key_service, build_change_request_service
from netops.infrastructure.db.engine import make_engine
from netops.infrastructure.db.unit_of_work import SqlUnitOfWork
from tests.fakes import PLAN, T0

URL = "/api/v1/change-requests"
DNS: dict[str, Any] = {
    "kind": "dns_record",
    "zone": "internal.example.com",
    "name": "billing",
    "type": "A",
    "value": "10.20.0.10",
}


@pytest.fixture
def client(db: Database) -> Iterator[TestClient]:
    from netops.api.app import create_app
    from netops.infrastructure.db.engine import database_is_ready

    app = create_app(
        service=build_change_request_service(db),
        authenticator=build_api_key_service(db),
        readiness=lambda: database_is_ready(db.engine),
    )
    with TestClient(app) as client:
        yield client


@pytest.fixture
def keys(db: Database) -> dict[str, dict[str, str]]:
    service = build_api_key_service(db)
    alice = service.issue("alice", {Role.REQUESTER}).plaintext
    bob = service.issue("bob", {Role.APPROVER}).plaintext
    return {"alice": {"X-API-Key": alice}, "bob": {"X-API-Key": bob}}


def mark_planned(db: Database, change_request_id: str) -> None:
    """Planning is done by the Temporal workflow (phase 2)."""
    from uuid import UUID

    with SqlUnitOfWork(db.sessions) as uow:
        cr = uow.change_requests.get(UUID(change_request_id))
        assert cr is not None
        cr.mark_planned(plan=PLAN, at=T0)
        uow.change_requests.save(cr)
        uow.commit()


def test_full_lifecycle_of_a_change(
    client: TestClient, db: Database, keys: dict[str, dict[str, str]]
) -> None:
    body = {"action": "create", "justification": "New internal endpoint", "target": DNS}
    created = client.post(URL, json=body, headers=keys["alice"])
    assert created.status_code == 201
    cr_id = created.json()["id"]

    duplicate = client.post(URL, json=body, headers=keys["alice"])
    assert duplicate.status_code == 422
    assert [v["code"] for v in duplicate.json()["violations"]] == ["CHG-001"]

    mark_planned(db, cr_id)
    own = client.post(f"{URL}/{cr_id}/approve", headers=keys["alice"])
    assert own.status_code == 403

    approved = client.post(
        f"{URL}/{cr_id}/approve", json={"comment": "Reviewed"}, headers=keys["bob"]
    )
    assert approved.status_code == 200

    loaded = client.get(f"{URL}/{cr_id}", headers=keys["alice"]).json()
    assert loaded["status"] == "approved"
    assert [(h["to_status"], h["actor"]) for h in loaded["history"]] == [
        ("submitted", "alice"),
        ("validated", "system"),
        ("planned", "system"),
        ("approved", "bob"),
    ]
    listing = client.get(f"{URL}?status=invalid", headers=keys["bob"]).json()
    assert listing["total"] == 1  # the refused duplicate is kept for the audit trail


def test_a_revoked_key_is_refused(
    client: TestClient, db: Database, keys: dict[str, dict[str, str]]
) -> None:
    assert client.get(URL, headers=keys["bob"]).status_code == 200

    key_id = keys["bob"]["X-API-Key"].split("_")[1]
    build_api_key_service(db).revoke(key_id)

    assert client.get(URL, headers=keys["bob"]).status_code == 401


def test_readiness_follows_the_database(client: TestClient) -> None:
    assert client.get("/health/ready").status_code == 200

    from netops.infrastructure.db.engine import database_is_ready

    unreachable = make_engine("postgresql+psycopg://nobody:x@127.0.0.1:1/none")
    assert database_is_ready(unreachable) is False


def test_the_production_factory_reads_its_settings_from_the_environment(
    postgres: PostgresContainer, engine: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NETOPS_DB_HOST", postgres.get_container_host_ip())
    monkeypatch.setenv("NETOPS_DB_PORT", str(postgres.get_exposed_port(5432)))
    monkeypatch.setenv("NETOPS_DB_NAME", "netops")
    monkeypatch.setenv("NETOPS_DB_USER", "netops")
    monkeypatch.setenv("NETOPS_DB_PASSWORD", "netops-test")

    with TestClient(bootstrap.create_app()) as client:
        assert client.get("/health/ready").status_code == 200
        assert client.get(URL).status_code == 401
