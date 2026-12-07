"""HTTP behaviour of /api/v1/change-requests, with in-memory adapters."""

from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from netops.domain.change_request.status import ChangeRequestStatus
from tests.fakes import PLAN, T0, InMemoryUnitOfWork
from tests.unit.api.conftest import FIREWALL, as_user

Submit = Callable[..., Any]
PROBLEM = "application/problem+json"


def mark_planned(uow: InMemoryUnitOfWork, change_request_id: str) -> None:
    """Planning is done by the Temporal workflow (phase 2); simulate it."""
    cr = uow.change_requests.get(UUID(change_request_id))
    assert cr is not None
    cr.mark_planned(plan=PLAN, at=T0)
    uow.change_requests.save(cr)


class TestAuthentication:
    @pytest.mark.parametrize("headers", [{}, {"X-API-Key": "stolen-key"}])
    def test_protected_endpoints_need_a_valid_key(
        self, client: TestClient, headers: dict[str, str]
    ) -> None:
        response = client.get("/api/v1/change-requests", headers=headers)

        assert response.status_code == 401
        assert response.headers["content-type"] == PROBLEM
        assert response.headers["www-authenticate"] == "ApiKey"
        assert response.json()["type"] == "/problems/unauthenticated"

    def test_health_probes_are_public(self, client: TestClient) -> None:
        assert client.get("/health/live").json() == {"status": "ok"}
        assert client.get("/health/ready").status_code == 200

    def test_readiness_reports_a_missing_dependency(self, client: TestClient, state: Any) -> None:
        state.ready = False
        response = client.get("/health/ready")

        assert response.status_code == 503
        assert response.headers["content-type"] == PROBLEM


class TestSubmit:
    def test_a_valid_change_is_created(self, submit: Submit) -> None:
        response = submit()
        body = response.json()

        assert response.status_code == 201
        assert response.headers["location"] == f"/api/v1/change-requests/{body['id']}"
        assert body["status"] == "validated"
        assert body["requester"] == "alice"
        assert body["kind"] == "firewall_rule"
        assert body["target"] == {**FIREWALL, "description": ""}
        assert [h["to_status"] for h in body["history"]] == ["submitted", "validated"]

    @pytest.mark.parametrize(
        "target",
        [
            {
                "kind": "dns_record",
                "zone": "Internal.Example.com.",
                "name": "Billing",
                "type": "A",
                "value": "10.20.0.10",
            },
            {"kind": "lb_backend", "target_group": "billing-tg", "address": "10.0.0.5", "port": 80},
        ],
    )
    def test_every_kind_of_target_is_supported(
        self, submit: Submit, target: dict[str, Any]
    ) -> None:
        response = submit(target)

        assert response.status_code == 201, response.json()
        assert response.json()["kind"] == target["kind"]

    def test_dns_names_come_back_normalised(self, submit: Submit) -> None:
        target = {
            "kind": "dns_record",
            "zone": "Internal.Example.com.",
            "name": "Billing",
            "type": "A",
            "value": "10.20.0.10",
        }
        returned = submit(target).json()["target"]

        assert (returned["zone"], returned["name"], returned["ttl"]) == (
            "internal.example.com",
            "billing",
            300,
        )

    def test_a_policy_violation_is_a_422_but_is_recorded(
        self, client: TestClient, submit: Submit
    ) -> None:
        response = submit({**FIREWALL, "peer": "0.0.0.0/0", "ports": "22"})
        problem = response.json()

        assert response.status_code == 422
        assert response.headers["content-type"] == PROBLEM
        assert problem["type"] == "/problems/policy-violation"
        assert {v["code"] for v in problem["violations"]} == {"FW-001", "FW-003"}
        stored = client.get(
            f"/api/v1/change-requests/{problem['change_request_id']}", headers=as_user("alice")
        )
        assert stored.json()["status"] == "invalid"
        assert problem["instance"] == f"/api/v1/change-requests/{problem['change_request_id']}"

    @pytest.mark.parametrize(
        ("target", "field"),
        [
            ({**FIREWALL, "peer": "10.0.0.5/24"}, None),  # domain value object refuses it
            ({**FIREWALL, "ports": "443; DROP TABLE"}, "target.firewall_rule.ports"),
            ({**FIREWALL, "kind": "vpn"}, "target"),
            ({"kind": "lb_backend", "target_group": "tg", "address": "nope", "port": 80}, None),
        ],
    )
    def test_malformed_input_is_a_validation_error(
        self, submit: Submit, target: dict[str, Any], field: str | None
    ) -> None:
        response = submit(target)
        problem = response.json()

        assert response.status_code == 422
        assert problem["type"] == "/problems/validation-error"
        if field:
            assert field in {e["field"] for e in problem["errors"]}

    def test_identity_cannot_be_forged_in_the_body(self, client: TestClient) -> None:
        response = client.post(
            "/api/v1/change-requests",
            json={
                "action": "create",
                "justification": "Billing needs the payments API",
                "target": FIREWALL,
                "requester": "bob",
            },
            headers=as_user("alice"),
        )
        assert response.status_code == 422
        assert "requester" in {e["field"] for e in response.json()["errors"]}

    def test_approvers_without_requester_role_cannot_submit(self, submit: Submit) -> None:
        response = submit(user="bob")
        assert response.status_code == 403
        assert response.json()["type"] == "/problems/forbidden"


class TestRead:
    def test_list_with_filters_and_pagination(self, client: TestClient, submit: Submit) -> None:
        submit()
        submit({**FIREWALL, "ports": "8443"})
        submit({**FIREWALL, "peer": "0.0.0.0/0", "ports": "22"})

        page = client.get("/api/v1/change-requests?limit=2", headers=as_user("bob")).json()
        assert (page["total"], page["limit"], page["offset"], len(page["items"])) == (3, 2, 0, 2)
        invalid = client.get(
            "/api/v1/change-requests?status=invalid", headers=as_user("bob")
        ).json()
        assert invalid["total"] == 1

    @pytest.mark.parametrize(
        "query", ["limit=0", "limit=101", "offset=-1", "status=done", "kind=x"]
    )
    def test_list_rejects_bad_parameters(self, client: TestClient, query: str) -> None:
        response = client.get(f"/api/v1/change-requests?{query}", headers=as_user("bob"))
        assert response.status_code == 422

    def test_unknown_and_malformed_ids(self, client: TestClient) -> None:
        unknown = client.get(f"/api/v1/change-requests/{uuid4()}", headers=as_user("bob"))
        malformed = client.get("/api/v1/change-requests/not-a-uuid", headers=as_user("bob"))

        assert unknown.status_code == 404
        assert unknown.json()["type"] == "/problems/not-found"
        assert malformed.status_code == 422

    def test_unknown_routes_are_problems_too(self, client: TestClient) -> None:
        response = client.get("/nope")
        assert response.status_code == 404
        assert response.headers["content-type"] == PROBLEM


class TestDecisions:
    def test_approve_a_planned_change(
        self, client: TestClient, submit: Submit, uow: InMemoryUnitOfWork
    ) -> None:
        cr_id = submit().json()["id"]
        mark_planned(uow, cr_id)

        response = client.post(
            f"/api/v1/change-requests/{cr_id}/approve",
            json={"comment": "Checked with SRE"},
            headers=as_user("bob"),
        )
        assert response.status_code == 200
        assert response.json()["status"] == ChangeRequestStatus.APPROVED
        assert response.json()["approver"] == "bob"

    def test_approve_without_a_body(
        self, client: TestClient, submit: Submit, uow: InMemoryUnitOfWork
    ) -> None:
        cr_id = submit().json()["id"]
        mark_planned(uow, cr_id)

        response = client.post(f"/api/v1/change-requests/{cr_id}/approve", headers=as_user("bob"))
        assert response.status_code == 200

    def test_approving_before_planning_is_a_conflict(
        self, client: TestClient, submit: Submit
    ) -> None:
        cr_id = submit().json()["id"]

        response = client.post(f"/api/v1/change-requests/{cr_id}/approve", headers=as_user("bob"))
        assert response.status_code == 409
        assert response.json()["type"] == "/problems/invalid-status"

    def test_requesters_cannot_approve(
        self, client: TestClient, submit: Submit, uow: InMemoryUnitOfWork
    ) -> None:
        cr_id = submit().json()["id"]
        mark_planned(uow, cr_id)

        response = client.post(f"/api/v1/change-requests/{cr_id}/approve", headers=as_user("carol"))
        assert response.status_code == 403

    def test_nobody_approves_their_own_change(
        self, client: TestClient, submit: Submit, uow: InMemoryUnitOfWork
    ) -> None:
        cr_id = submit(user="dave").json()["id"]
        mark_planned(uow, cr_id)

        response = client.post(f"/api/v1/change-requests/{cr_id}/approve", headers=as_user("dave"))
        assert response.status_code == 403
        assert response.json()["type"] == "/problems/segregation-of-duties"

    def test_reject_needs_a_reason(
        self, client: TestClient, submit: Submit, uow: InMemoryUnitOfWork
    ) -> None:
        cr_id = submit().json()["id"]
        mark_planned(uow, cr_id)
        url = f"/api/v1/change-requests/{cr_id}/reject"

        assert client.post(url, json={}, headers=as_user("bob")).status_code == 422
        response = client.post(url, json={"reason": "Use the shared LB"}, headers=as_user("bob"))
        assert response.status_code == 200
        assert response.json()["status"] == "rejected"

    def test_cancel_by_the_requester_only(self, client: TestClient, submit: Submit) -> None:
        cr_id = submit().json()["id"]
        url = f"/api/v1/change-requests/{cr_id}/cancel"

        other = client.post(url, json={"reason": "mine"}, headers=as_user("carol"))
        own = client.post(url, json={"reason": "No longer needed"}, headers=as_user("alice"))
        again = client.post(url, json={"reason": "twice"}, headers=as_user("alice"))

        assert other.status_code == 403
        assert own.status_code == 200
        assert own.json()["status"] == "cancelled"
        assert again.status_code == 409


def test_a_concurrent_write_is_a_409(
    client: TestClient, submit: Submit, monkeypatch: pytest.MonkeyPatch
) -> None:
    from netops.application.errors import ConflictError

    cr_id = submit().json()["id"]

    def conflict(*args: object, **kwargs: object) -> None:
        raise ConflictError("the change request was modified by someone else")

    monkeypatch.setattr(client.app.state.service, "cancel", conflict)  # type: ignore[attr-defined]
    response = client.post(
        f"/api/v1/change-requests/{cr_id}/cancel", json={"reason": "x"}, headers=as_user("alice")
    )

    assert response.status_code == 409
    assert response.json()["type"] == "/problems/conflict"


class TestProgress:
    def test_progress_of_a_running_workflow(
        self, client: TestClient, submit: Submit, orchestrator: Any
    ) -> None:
        from datetime import UTC, datetime

        from netops.application.orchestration import WorkflowProgress

        cr_id = submit().json()["id"]
        orchestrator.progresses[UUID(cr_id)] = WorkflowProgress(
            "awaiting_decision", datetime(2026, 12, 10, 9, tzinfo=UTC)
        )

        response = client.get(f"/api/v1/change-requests/{cr_id}/progress", headers=as_user("bob"))
        assert response.status_code == 200
        assert response.json() == {
            "stage": "awaiting_decision",
            "approval_deadline": "2026-12-10T09:00:00Z",
        }

    def test_no_workflow_is_a_404(self, client: TestClient, submit: Submit) -> None:
        cr_id = submit().json()["id"]
        response = client.get(f"/api/v1/change-requests/{cr_id}/progress", headers=as_user("bob"))
        assert response.status_code == 404

    def test_workflow_engine_down_is_a_503(
        self, client: TestClient, submit: Submit, orchestrator: Any
    ) -> None:
        cr_id = submit().json()["id"]
        orchestrator.down = True
        response = client.get(f"/api/v1/change-requests/{cr_id}/progress", headers=as_user("bob"))
        assert response.status_code == 503
        assert response.json()["type"] == "/problems/unavailable"

    def test_the_plan_is_returned_for_the_approver(
        self, client: TestClient, submit: Submit, uow: InMemoryUnitOfWork
    ) -> None:
        cr_id = submit().json()["id"]
        assert (
            client.get(f"/api/v1/change-requests/{cr_id}", headers=as_user("bob")).json()["plan"]
            is None
        )
        mark_planned(uow, cr_id)
        body = client.get(f"/api/v1/change-requests/{cr_id}", headers=as_user("bob")).json()
        assert body["plan"] == PLAN
