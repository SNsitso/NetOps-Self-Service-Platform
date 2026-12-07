"""Self-service portal: sign-in, CSRF, pages and decisions, through the real FastAPI app."""

import re
from collections.abc import Callable
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from netops.api.portal.security import LOGIN_CSRF_COOKIE, SESSION_COOKIE, csrf_token
from netops.application.orchestration import WorkflowProgress
from netops.domain.change_request.status import ChangeRequestStatus as S
from tests.fakes import PLAN, T0, FakeOrchestrator, InMemoryUnitOfWork

FIREWALL_FORM = {
    "kind": "firewall_rule",
    "action": "create",
    "security_group": "payments-api",
    "direction": "ingress",
    "protocol": "tcp",
    "ports": "443",
    "peer": "10.20.0.0/16",
    "description": "",
    "justification": "Billing needs the payments API",
}


@pytest.fixture
def portal(client: TestClient) -> TestClient:
    # https: the session cookie is Secure (and __Host-), so a browser only sends it over TLS.
    return TestClient(client.app, base_url="https://testserver", follow_redirects=False)


def login_token(portal: TestClient) -> str:
    page = portal.get("/portal/login")
    found = re.search(r'name="csrf_token" value="([^"]+)"', page.text)
    assert found is not None
    return found[1]


@pytest.fixture
def sign_in(portal: TestClient) -> Callable[[str], TestClient]:
    def _sign_in(name: str) -> TestClient:
        portal.cookies.clear()
        response = portal.post(
            "/portal/login", data={"api_key": f"{name}-key", "csrf_token": login_token(portal)}
        )
        assert response.status_code == 303, response.text
        return portal

    return _sign_in


def csrf(name: str) -> str:
    return csrf_token(f"{name}-key")


def new_change(portal: TestClient, user: str = "alice", **fields: str) -> str:
    response = portal.post(
        "/portal/requests", data={**FIREWALL_FORM, **fields, "csrf_token": csrf(user)}
    )
    assert response.status_code == 303, response.text
    return response.headers["location"].rsplit("/", 1)[-1]


def plan(uow: InMemoryUnitOfWork, change_request_id: str) -> None:
    cr = uow.change_requests.get(UUID(change_request_id))
    assert cr is not None
    cr.mark_planned(plan=PLAN + '\n  + resource "aws_security_group_rule" "r" {', at=T0)
    uow.change_requests.save(cr)


def status(uow: InMemoryUnitOfWork, change_request_id: str) -> S:
    cr = uow.change_requests.get(UUID(change_request_id))
    assert cr is not None
    return cr.status


class TestSignIn:
    def test_pages_need_a_session(self, portal: TestClient) -> None:
        for path in ["/portal/requests", "/portal/requests/new", "/portal/approvals"]:
            response = portal.get(path)
            assert response.status_code == 303
            assert response.headers["location"] == "/portal/login"

    def test_htmx_polls_without_a_session_send_the_page_to_sign_in(
        self, portal: TestClient
    ) -> None:
        response = portal.get(f"/portal/requests/{uuid4()}/live", headers={"HX-Request": "true"})
        assert response.status_code == 204
        assert response.headers["HX-Redirect"] == "/portal/login"

    def test_the_root_goes_to_my_requests(self, portal: TestClient) -> None:
        assert portal.get("/portal").headers["location"] == "/portal/requests"

    def test_a_valid_key_opens_a_hardened_session(self, portal: TestClient) -> None:
        response = portal.post(
            "/portal/login", data={"api_key": " alice-key ", "csrf_token": login_token(portal)}
        )

        assert response.status_code == 303
        assert response.headers["location"] == "/portal/requests"
        cookie = next(
            c for c in response.headers.get_list("set-cookie") if c.startswith(SESSION_COOKIE)
        )
        for attribute in ["HttpOnly", "Secure", "SameSite=strict", "Path=/", "Max-Age=28800"]:
            assert attribute in cookie
        assert "Domain" not in cookie
        assert "alice" in portal.get("/portal/requests").text

    @pytest.mark.parametrize("key", ["stolen-key", "", "x" * 300])
    def test_an_unknown_key_is_refused(self, portal: TestClient, key: str) -> None:
        response = portal.post(
            "/portal/login", data={"api_key": key, "csrf_token": login_token(portal)}
        )
        assert response.status_code in {401, 422}
        assert SESSION_COOKIE not in response.cookies

    def test_the_error_does_not_say_why(self, portal: TestClient) -> None:
        response = portal.post(
            "/portal/login", data={"api_key": "stolen-key", "csrf_token": login_token(portal)}
        )
        assert response.status_code == 401
        assert "This API key is not valid." in response.text

    def test_login_csrf_is_refused(self, portal: TestClient) -> None:
        # A page on another site posts the attacker's key: no SameSite=Strict cookie comes with it.
        response = portal.post(
            "/portal/login", data={"api_key": "mallory-key", "csrf_token": "forged"}
        )
        assert response.status_code == 403
        login_token(portal)
        response = portal.post(
            "/portal/login", data={"api_key": "alice-key", "csrf_token": "forged"}
        )
        assert response.status_code == 403
        assert portal.cookies.get(LOGIN_CSRF_COOKIE)  # a fresh token to try again

    def test_a_revoked_key_is_locked_out_at_once(
        self, sign_in: Callable[[str], TestClient], client: TestClient
    ) -> None:
        portal = sign_in("alice")
        client.app.state.authenticator.keys.pop("alice-key")  # type: ignore[attr-defined]
        assert portal.get("/portal/requests").status_code == 303

    def test_sign_out(self, sign_in: Callable[[str], TestClient]) -> None:
        portal = sign_in("alice")
        response = portal.post("/portal/logout", data={"csrf_token": csrf("alice")})
        assert response.status_code == 303
        assert response.headers["location"] == "/portal/login"
        assert SESSION_COOKIE not in portal.cookies
        assert portal.get("/portal/requests").status_code == 303


class TestCsrf:
    def test_forms_without_the_token_are_refused(
        self, sign_in: Callable[[str], TestClient], uow: InMemoryUnitOfWork
    ) -> None:
        portal = sign_in("alice")
        for token in [None, "", csrf("bob")]:
            data = dict(FIREWALL_FORM) | ({"csrf_token": token} if token is not None else {})
            response = portal.post("/portal/requests", data=data)
            assert response.status_code == 403
            assert "not sent by this portal" in response.text
        assert uow.change_requests.rows == {}

    def test_htmx_sends_the_token_in_a_header(self, sign_in: Callable[[str], TestClient]) -> None:
        portal = sign_in("alice")
        page = portal.get("/portal/requests")
        assert f'hx-headers=\'{{"X-CSRF-Token": "{csrf("alice")}"}}\'' in page.text
        response = portal.post(
            "/portal/logout", headers={"X-CSRF-Token": csrf("alice"), "HX-Request": "true"}
        )
        assert response.status_code == 303


class TestSecurityHeaders:
    def test_portal_pages_have_a_strict_policy(self, portal: TestClient) -> None:
        response = portal.get("/portal/login")
        policy = response.headers["Content-Security-Policy"]
        assert "default-src 'self'" in policy
        assert "frame-ancestors 'none'" in policy
        assert "unsafe-inline" not in policy
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Cache-Control"] == "no-store"

    def test_static_files_are_served_locally_and_cached(self, portal: TestClient) -> None:
        htmx = portal.get("/portal/static/htmx-2.0.4.min.js")
        assert htmx.status_code == 200
        assert htmx.text.startswith("var htmx=")
        assert htmx.headers["Cache-Control"] == "public, max-age=3600"
        assert portal.get("/portal/static/portal.css").status_code == 200

    def test_the_rest_api_is_untouched(self, client: TestClient) -> None:
        assert "Content-Security-Policy" not in client.get("/health/live").headers

    def test_the_portal_is_not_in_the_api_contract(self, client: TestClient) -> None:
        assert not [path for path in client.app.openapi()["paths"] if path.startswith("/portal")]  # type: ignore[attr-defined]


class TestNewRequest:
    @pytest.mark.parametrize(
        ("kind", "fields"),
        [
            ("firewall_rule", ["security_group", "direction", "protocol", "ports", "peer"]),
            ("dns_record", ["zone", "name", "type", "value", "ttl"]),
            ("lb_backend", ["target_group", "address", "port"]),
        ],
    )
    def test_one_form_per_kind(
        self, sign_in: Callable[[str], TestClient], kind: str, fields: list[str]
    ) -> None:
        page = sign_in("alice").get(f"/portal/requests/new?kind={kind}")
        assert page.status_code == 200
        assert f'name="kind" value="{kind}"' in page.text
        for name in fields:
            assert f'name="{name}"' in page.text

    def test_an_unknown_kind_shows_the_default_form(
        self, sign_in: Callable[[str], TestClient]
    ) -> None:
        page = sign_in("alice").get("/portal/requests/new?kind=vpn")
        assert 'name="kind" value="firewall_rule"' in page.text

    def test_a_valid_request_is_validated_and_its_workflow_started(
        self,
        sign_in: Callable[[str], TestClient],
        uow: InMemoryUnitOfWork,
        orchestrator: FakeOrchestrator,
    ) -> None:
        cr_id = new_change(sign_in("alice"))

        assert status(uow, cr_id) is S.VALIDATED
        assert orchestrator.started == [UUID(cr_id)]

    def test_dns_and_lb_requests(
        self, sign_in: Callable[[str], TestClient], uow: InMemoryUnitOfWork
    ) -> None:
        portal = sign_in("alice")
        dns = new_change(
            portal,
            kind="dns_record",
            zone="internal.example.com",
            name="billing",
            type="A",
            value="10.20.0.10",
            ttl="",  # empty: the default TTL applies
        )
        lb = new_change(
            portal, kind="lb_backend", target_group="billing-tg", address="10.0.0.5", port="8080"
        )
        assert status(uow, dns) is S.VALIDATED
        assert status(uow, lb) is S.VALIDATED

    def test_mistakes_are_shown_next_to_the_fields_and_input_is_kept(
        self, sign_in: Callable[[str], TestClient], uow: InMemoryUnitOfWork
    ) -> None:
        response = sign_in("alice").post(
            "/portal/requests",
            data={
                **FIREWALL_FORM,
                "security_group": "Not Valid",
                "justification": "short",
                "csrf_token": csrf("alice"),
            },
        )

        assert response.status_code == 422
        assert 'id="e-security_group"' in response.text
        assert "at least 10 characters" in response.text
        assert 'value="Not Valid"' in response.text
        assert uow.change_requests.rows == {}

    def test_domain_errors_are_shown_on_the_form(
        self, sign_in: Callable[[str], TestClient]
    ) -> None:
        response = sign_in("alice").post(
            "/portal/requests",
            data={**FIREWALL_FORM, "peer": "10.20.0.1/16", "csrf_token": csrf("alice")},
        )
        assert response.status_code == 422
        assert 'role="alert"' in response.text
        assert "10.20.0.1/16" in response.text

    def test_a_missing_kind(self, sign_in: Callable[[str], TestClient]) -> None:
        data = {k: v for k, v in FIREWALL_FORM.items() if k != "kind"}
        response = sign_in("alice").post(
            "/portal/requests", data={**data, "csrf_token": csrf("alice")}
        )
        assert response.status_code == 422
        assert "choose a type of change" in response.text

    def test_a_policy_violation_is_recorded_and_explained(
        self, sign_in: Callable[[str], TestClient], uow: InMemoryUnitOfWork
    ) -> None:
        portal = sign_in("alice")
        cr_id = new_change(portal, peer="0.0.0.0/0", ports="22")

        assert status(uow, cr_id) is S.INVALID
        page = portal.get(f"/portal/requests/{cr_id}")
        assert "Refused by the network policy" in page.text
        assert "FW-001" in page.text and "FW-003" in page.text

    def test_only_requesters_can_submit(self, sign_in: Callable[[str], TestClient]) -> None:
        response = sign_in("bob").post(
            "/portal/requests", data={**FIREWALL_FORM, "csrf_token": csrf("bob")}
        )
        assert response.status_code == 403
        assert "requester role" in response.text


class TestMyRequests:
    def test_lists_only_my_requests_with_a_live_status(
        self, sign_in: Callable[[str], TestClient]
    ) -> None:
        portal = sign_in("carol")
        theirs = new_change(portal, "carol", ports="8443")
        portal = sign_in("alice")
        mine = new_change(portal)

        page = portal.get("/portal/requests")
        assert mine in page.text
        assert theirs not in page.text
        assert f'hx-get="/portal/requests/{mine}/row-status"' in page.text

    def test_nothing_yet(self, sign_in: Callable[[str], TestClient]) -> None:
        assert "not requested any change yet" in sign_in("alice").get("/portal/requests").text

    def test_a_finished_change_stops_polling(
        self, sign_in: Callable[[str], TestClient], uow: InMemoryUnitOfWork
    ) -> None:
        portal = sign_in("alice")
        cr_id = new_change(portal)
        fragment = portal.get(f"/portal/requests/{cr_id}/row-status")
        assert "hx-trigger" in fragment.text
        assert "<html" not in fragment.text  # a fragment, not a page

        portal.post(
            f"/portal/requests/{cr_id}/cancel",
            data={"comment": "Not needed", "csrf_token": csrf("alice")},
        )
        fragment = portal.get(f"/portal/requests/{cr_id}/row-status")
        assert "cancelled" in fragment.text
        assert "hx-trigger" not in fragment.text


class TestDetail:
    def test_shows_the_request_the_plan_and_the_live_stage(
        self,
        sign_in: Callable[[str], TestClient],
        uow: InMemoryUnitOfWork,
        orchestrator: FakeOrchestrator,
    ) -> None:
        portal = sign_in("alice")
        cr_id = new_change(portal)
        plan(uow, cr_id)
        orchestrator.progresses[UUID(cr_id)] = WorkflowProgress(
            stage="awaiting_decision", approval_deadline=T0 + timedelta(hours=72)
        )

        page = portal.get(f"/portal/requests/{cr_id}")
        assert page.status_code == 200
        assert "payments-api: ingress tcp/443 from 10.20.0.0/16" in page.text
        assert "Waiting for an approver" in page.text
        assert "Decision needed before 2026-12-10 09:00 UTC" in page.text
        assert '<span class="plan-add">' in page.text
        assert f"/portal/requests/{cr_id}/live?since=planned" in page.text

    def test_user_input_is_escaped(
        self, sign_in: Callable[[str], TestClient], uow: InMemoryUnitOfWork
    ) -> None:
        portal = sign_in("alice")
        cr_id = new_change(portal, justification="<script>alert('pwned')</script> needed")

        page = portal.get(f"/portal/requests/{cr_id}")
        assert "<script>alert" not in page.text
        assert "&lt;script&gt;alert(&#39;pwned&#39;)&lt;/script&gt;" in page.text

    @pytest.mark.parametrize("cr_id", ["not-a-uuid", str(uuid4())])
    def test_unknown_change(self, sign_in: Callable[[str], TestClient], cr_id: str) -> None:
        response = sign_in("alice").get(f"/portal/requests/{cr_id}")
        assert response.status_code == 404
        assert "does not exist" in response.text

    def test_the_workflow_engine_being_down_is_shown(
        self, sign_in: Callable[[str], TestClient], orchestrator: FakeOrchestrator
    ) -> None:
        portal = sign_in("alice")
        cr_id = new_change(portal)
        orchestrator.down = True
        page = portal.get(f"/portal/requests/{cr_id}")
        assert page.status_code == 200
        assert "Workflow engine unreachable" in page.text

    def test_live_asks_for_a_reload_when_the_status_moved(
        self, sign_in: Callable[[str], TestClient], uow: InMemoryUnitOfWork
    ) -> None:
        portal = sign_in("alice")
        cr_id = new_change(portal)
        same = portal.get(f"/portal/requests/{cr_id}/live?since=validated")
        assert "HX-Refresh" not in same.headers

        plan(uow, cr_id)
        moved = portal.get(f"/portal/requests/{cr_id}/live?since=validated")
        assert moved.headers["HX-Refresh"] == "true"
        assert "planned" in moved.text


class TestDecisions:
    @pytest.fixture
    def planned(self, sign_in: Callable[[str], TestClient], uow: InMemoryUnitOfWork) -> str:
        cr_id = new_change(sign_in("alice"))
        plan(uow, cr_id)
        return cr_id

    def test_an_approver_sees_the_decision_buttons(
        self, sign_in: Callable[[str], TestClient], planned: str
    ) -> None:
        page = sign_in("bob").get(f"/portal/requests/{planned}")
        assert f'action="/portal/requests/{planned}/approve"' in page.text
        assert f'action="/portal/requests/{planned}/reject"' in page.text

    def test_a_requester_only_sees_cancel(
        self, sign_in: Callable[[str], TestClient], planned: str
    ) -> None:
        page = sign_in("alice").get(f"/portal/requests/{planned}")
        assert "/approve" not in page.text
        assert f'action="/portal/requests/{planned}/cancel"' in page.text

    def test_an_approver_never_decides_on_their_own_request(
        self, sign_in: Callable[[str], TestClient], uow: InMemoryUnitOfWork
    ) -> None:
        portal = sign_in("dave")
        cr_id = new_change(portal, "dave")
        plan(uow, cr_id)

        page = portal.get(f"/portal/requests/{cr_id}")
        assert "/approve" not in page.text
        assert "four-eyes" in page.text
        # Even if the button is forged, the use case refuses.
        response = portal.post(
            f"/portal/requests/{cr_id}/approve", data={"csrf_token": csrf("dave")}
        )
        assert response.status_code == 409
        assert status(uow, cr_id) is S.PLANNED

    def test_approve(
        self,
        sign_in: Callable[[str], TestClient],
        planned: str,
        uow: InMemoryUnitOfWork,
        orchestrator: FakeOrchestrator,
    ) -> None:
        response = sign_in("bob").post(
            f"/portal/requests/{planned}/approve",
            data={"comment": "Checked with SRE", "csrf_token": csrf("bob")},
        )
        assert response.status_code == 303
        assert response.headers["location"] == f"/portal/requests/{planned}"
        assert status(uow, planned) is S.APPROVED
        assert orchestrator.signalled == [UUID(planned)]

    def test_reject_needs_a_reason(
        self, sign_in: Callable[[str], TestClient], planned: str, uow: InMemoryUnitOfWork
    ) -> None:
        portal = sign_in("bob")
        response = portal.post(
            f"/portal/requests/{planned}/reject", data={"comment": " ", "csrf_token": csrf("bob")}
        )
        assert response.status_code == 422
        assert "give a reason" in response.text

        response = portal.post(
            f"/portal/requests/{planned}/reject",
            data={"comment": "Use the shared ingress", "csrf_token": csrf("bob")},
        )
        assert response.status_code == 303
        assert status(uow, planned) is S.REJECTED

    def test_a_requester_cannot_approve(
        self, sign_in: Callable[[str], TestClient], planned: str, uow: InMemoryUnitOfWork
    ) -> None:
        response = sign_in("carol").post(
            f"/portal/requests/{planned}/approve", data={"csrf_token": csrf("carol")}
        )
        assert response.status_code == 403
        assert status(uow, planned) is S.PLANNED

    def test_only_the_requester_or_an_approver_cancels(
        self, sign_in: Callable[[str], TestClient], planned: str, uow: InMemoryUnitOfWork
    ) -> None:
        response = sign_in("carol").post(
            f"/portal/requests/{planned}/cancel",
            data={"comment": "Not mine", "csrf_token": csrf("carol")},
        )
        assert response.status_code == 403
        response = sign_in("alice").post(
            f"/portal/requests/{planned}/cancel",
            data={"comment": "Not needed any more", "csrf_token": csrf("alice")},
        )
        assert response.status_code == 303
        assert status(uow, planned) is S.CANCELLED

    def test_a_decision_too_late_is_explained(
        self, sign_in: Callable[[str], TestClient], planned: str
    ) -> None:
        portal = sign_in("bob")
        portal.post(
            f"/portal/requests/{planned}/reject",
            data={"comment": "No", "csrf_token": csrf("bob")},
        )
        response = portal.post(
            f"/portal/requests/{planned}/approve", data={"csrf_token": csrf("bob")}
        )
        assert response.status_code == 409
        assert "cannot move a change request from &#39;rejected&#39;" in response.text


class TestApprovals:
    def test_lists_the_changes_waiting_for_a_decision(
        self, sign_in: Callable[[str], TestClient], uow: InMemoryUnitOfWork
    ) -> None:
        portal = sign_in("alice")
        waiting = new_change(portal)
        plan(uow, waiting)
        not_yet = new_change(portal, ports="8443")

        page = sign_in("bob").get("/portal/approvals")
        assert page.status_code == 200
        assert waiting in page.text
        assert not_yet not in page.text
        assert 'href="/portal/approvals"' in page.text

    def test_empty(self, sign_in: Callable[[str], TestClient]) -> None:
        assert "Nothing is waiting" in sign_in("bob").get("/portal/approvals").text

    def test_approvers_only(self, sign_in: Callable[[str], TestClient]) -> None:
        portal = sign_in("alice")
        assert portal.get("/portal/approvals").status_code == 403
        assert 'href="/portal/approvals"' not in portal.get("/portal/requests").text
