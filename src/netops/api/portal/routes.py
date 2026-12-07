"""Portal pages. Thin: every decision is taken by the use cases and the domain."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, Form, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from starlette.middleware.base import RequestResponseEndpoint

from netops.api.dependencies import Service
from netops.api.portal import security, views
from netops.api.portal.forms import GENERAL, TARGET_FIELDS, parse_change_form
from netops.api.portal.security import PortalSession
from netops.api.schemas import target_from_domain
from netops.application.change_requests import ChangeRequestService
from netops.application.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnavailableError,
)
from netops.application.identity import Role
from netops.application.orchestration import WorkflowProgress
from netops.application.ports import Authenticator
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.status import ChangeRequestStatus, can_transition
from netops.domain.change_request.target import ChangeAction
from netops.domain.dns.record import DnsRecordType
from netops.domain.errors import DomainError
from netops.domain.firewall.rule import Direction
from netops.domain.shared.network import Protocol

HERE = Path(__file__).parent
PREFIX = "/portal"
POLL_EVERY = "5s"

environment = Environment(
    loader=FileSystemLoader(HERE / "templates"),
    autoescape=True,  # every {{ value }} is HTML-escaped: user input cannot inject markup
    trim_blocks=True,
    lstrip_blocks=True,
)
environment.filters.update(
    describe=views.describe,
    status_tone=views.status_tone,
    status_label=views.status_label,
    plan_tone=views.plan_tone,
    when=views.when,
)
environment.globals.update(
    KIND_LABELS=views.KIND_LABELS,
    STAGE_LABELS=views.STAGE_LABELS,
    POLL_EVERY=POLL_EVERY,
)
templates = Jinja2Templates(env=environment)

router = APIRouter(prefix=PREFIX, include_in_schema=False)


class LoginRequired(Exception):
    """No session cookie, or its key is unknown or revoked."""


class CsrfRejected(Exception):
    """A state-changing request without the right CSRF token."""


class PageNotFound(Exception):
    """Unknown change request, or a malformed id."""


# --- Dependencies ------------------------------------------------------------------------


def current_session(request: Request) -> PortalSession:
    authenticator: Authenticator = request.app.state.authenticator
    api_key = request.cookies.get(security.SESSION_COOKIE)
    principal = authenticator.authenticate(api_key) if api_key else None
    if principal is None or api_key is None:
        raise LoginRequired
    return PortalSession(principal=principal, csrf=security.csrf_token(api_key))


async def checked_session(
    request: Request, session: Annotated[PortalSession, Depends(current_session)]
) -> PortalSession:
    """Session of a state-changing request: the CSRF token must come with it."""
    given = request.headers.get(security.CSRF_HEADER)
    if given is None:
        value = (await request.form()).get(security.CSRF_FIELD)
        given = value if isinstance(value, str) else None
    if not security.same_token(session.csrf, given):
        raise CsrfRejected
    return session


Session = Annotated[PortalSession, Depends(current_session)]
CheckedSession = Annotated[PortalSession, Depends(checked_session)]


# --- Helpers -----------------------------------------------------------------------------


def render(
    request: Request,
    name: str,
    session: PortalSession | None,
    *,
    status_code: int = 200,
    **context: Any,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request, name, {"session": session, **context}, status_code=status_code
    )


def redirect(path: str) -> RedirectResponse:
    # 303: the browser follows with a GET, so a refresh never re-submits a form.
    return RedirectResponse(path, status_code=303)


def load(service: ChangeRequestService, change_request_id: str) -> ChangeRequest:
    try:
        return service.get(UUID(change_request_id))
    except (ValueError, NotFoundError) as exc:
        raise PageNotFound from exc


def live_progress(
    service: ChangeRequestService, change_request: ChangeRequest
) -> tuple[WorkflowProgress | None, bool]:
    """The workflow stage, and whether the workflow engine could be asked."""
    try:
        return service.progress(change_request.id), True
    except NotFoundError:
        return None, True  # no workflow: refused by the policy, or not started yet
    except UnavailableError:
        return None, False


def detail(
    request: Request,
    service: ChangeRequestService,
    session: PortalSession,
    change_request: ChangeRequest,
    *,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    principal = session.principal
    progress, reachable = live_progress(service, change_request)
    target = target_from_domain(change_request.target).model_dump(mode="json", exclude={"kind"})
    return render(
        request,
        "detail.html",
        session,
        status_code=status_code,
        cr=change_request,
        target=target,
        progress=progress,
        reachable=reachable,
        error=error,
        # Hints for which buttons to show; the use cases enforce the rules either way.
        can_decide=principal.has(Role.APPROVER)
        and change_request.status is ChangeRequestStatus.PLANNED
        and change_request.requester != principal.name,
        can_cancel=(principal.name == change_request.requester or principal.has(Role.APPROVER))
        and can_transition(change_request.status, ChangeRequestStatus.CANCELLED),
    )


# --- Sign-in -----------------------------------------------------------------------------


@router.get("")
def home() -> RedirectResponse:
    return redirect(f"{PREFIX}/requests")


@router.get("/login")
def login_page(request: Request) -> HTMLResponse:
    token = security.new_login_token()
    response = render(request, "login.html", None, login_token=token)
    security.set_login_token(response, token)
    return response


@router.post("/login")
def login(
    request: Request,
    api_key: Annotated[str, Form(max_length=200)],
    csrf_token: Annotated[str, Form(max_length=100)],
) -> Response:
    cookie = request.cookies.get(security.LOGIN_CSRF_COOKIE)
    if cookie is None or not security.same_token(cookie, csrf_token):
        return _login_error(request, "Your sign-in form expired. Please try again.", 403)
    authenticator: Authenticator = request.app.state.authenticator
    api_key = api_key.strip()
    if authenticator.authenticate(api_key) is None:
        # Same answer for an unknown, malformed or revoked key: nothing to learn by guessing.
        return _login_error(request, "This API key is not valid.", 401)
    response = redirect(f"{PREFIX}/requests")
    security.start_session(response, api_key)
    return response


def _login_error(request: Request, message: str, status_code: int) -> HTMLResponse:
    token = security.new_login_token()
    response = render(
        request, "login.html", None, login_token=token, error=message, status_code=status_code
    )
    security.set_login_token(response, token)
    return response


@router.post("/logout")
def logout(session: CheckedSession) -> RedirectResponse:
    response = redirect(f"{PREFIX}/login")
    security.end_session(response)
    return response


# --- Requester pages ---------------------------------------------------------------------


@router.get("/requests")
def my_requests(request: Request, service: Service, session: Session) -> HTMLResponse:
    page = service.search(requester=session.principal.name, limit=100)
    return render(request, "requests.html", session, page=page, nav="mine")


@router.get("/requests/new")
def new_request(
    request: Request,
    session: Session,
    kind: Annotated[str, Query(max_length=30)] = "firewall_rule",
) -> HTMLResponse:
    if kind not in TARGET_FIELDS:
        kind = "firewall_rule"
    return _form(request, session, values={"kind": kind, "action": "create"}, errors={})


def _form(
    request: Request,
    session: PortalSession,
    *,
    values: dict[str, str],
    errors: dict[str, str],
    status_code: int = 200,
) -> HTMLResponse:
    return render(
        request,
        "new.html",
        session,
        status_code=status_code,
        nav="new",
        values=values,
        errors=errors,
        general_error=errors.get(GENERAL),
        kind=values.get("kind") if values.get("kind") in TARGET_FIELDS else "firewall_rule",
        actions=list(ChangeAction),
        directions=list(Direction),
        protocols=list(Protocol),
        record_types=list(DnsRecordType),
    )


@router.post("/requests")
async def submit(request: Request, service: Service, session: CheckedSession) -> Response:
    form = parse_change_form(await request.form())
    if form.target is None or form.action is None:
        return _form(request, session, values=form.values, errors=form.errors, status_code=422)
    try:
        change_request = service.submit(
            session.principal,
            action=form.action,
            target=form.target,
            justification=form.justification,
        )
    except PermissionDeniedError:
        errors = {GENERAL: "Only people with the requester role can submit changes."}
        return _form(request, session, values=form.values, errors=errors, status_code=403)
    return redirect(f"{PREFIX}/requests/{change_request.id}")


@router.get("/requests/{change_request_id}")
def show(
    request: Request, service: Service, session: Session, change_request_id: str
) -> HTMLResponse:
    return detail(request, service, session, load(service, change_request_id))


@router.get("/requests/{change_request_id}/live")
def live(
    request: Request,
    service: Service,
    session: Session,
    change_request_id: str,
    since: Annotated[str, Query(max_length=30)] = "",
) -> HTMLResponse:
    """Polled by HTMX while the change is in progress."""
    change_request = load(service, change_request_id)
    progress, reachable = live_progress(service, change_request)
    response = render(
        request, "_live.html", session, cr=change_request, progress=progress, reachable=reachable
    )
    if since and since != change_request.status:
        # The status moved: reload the whole page (history, plan, buttons change too).
        response.headers["HX-Refresh"] = "true"
    return response


@router.get("/requests/{change_request_id}/row-status")
def row_status(
    request: Request, service: Service, session: Session, change_request_id: str
) -> HTMLResponse:
    """Polled by HTMX for each unfinished change in "My requests"."""
    return render(request, "_row_status.html", session, cr=load(service, change_request_id))


@router.post("/requests/{change_request_id}/{decision}")
def decide(
    request: Request,
    service: Service,
    session: CheckedSession,
    change_request_id: str,
    decision: Literal["approve", "reject", "cancel"],
    comment: Annotated[str, Form(max_length=1000)] = "",
) -> Response:
    change_request = load(service, change_request_id)
    text = comment.strip()
    try:
        if decision == "approve":
            service.approve(session.principal, change_request.id, comment=text or None)
        elif not text:
            return detail(
                request,
                service,
                session,
                change_request,
                error="Please give a reason.",
                status_code=422,
            )
        elif decision == "reject":
            service.reject(session.principal, change_request.id, reason=text)
        else:
            service.cancel(session.principal, change_request.id, reason=text)
    except (DomainError, PermissionDeniedError, ConflictError) as exc:
        current = load(service, change_request_id)
        code = 403 if isinstance(exc, PermissionDeniedError) else 409
        return detail(request, service, session, current, error=str(exc), status_code=code)
    return redirect(f"{PREFIX}/requests/{change_request.id}")


# --- Approver page -----------------------------------------------------------------------


@router.get("/approvals")
def approvals(request: Request, service: Service, session: Session) -> HTMLResponse:
    if not session.is_approver:
        return render(
            request,
            "error.html",
            session,
            status_code=403,
            title="Approvers only",
            message="This page lists the changes waiting for an approver.",
        )
    page = service.search(status=ChangeRequestStatus.PLANNED, limit=100)
    return render(request, "approvals.html", session, page=page, nav="approvals")


# --- Wiring ------------------------------------------------------------------------------


def register_portal(app: FastAPI) -> None:
    app.mount(f"{PREFIX}/static", StaticFiles(directory=HERE / "static"), name="portal-static")
    app.include_router(router)

    @app.exception_handler(LoginRequired)
    def _login_required(request: Request, exc: LoginRequired) -> Response:
        if request.headers.get("HX-Request"):
            # An HTMX poll after the session ended: let HTMX send the whole page to sign-in.
            return Response(status_code=204, headers={"HX-Redirect": f"{PREFIX}/login"})
        return redirect(f"{PREFIX}/login")

    @app.exception_handler(CsrfRejected)
    def _csrf(request: Request, exc: CsrfRejected) -> HTMLResponse:
        return render(
            request,
            "error.html",
            None,
            status_code=403,
            title="Request refused",
            message="The form was not sent by this portal. Reload the page and try again.",
        )

    @app.exception_handler(PageNotFound)
    def _not_found(request: Request, exc: PageNotFound) -> HTMLResponse:
        return render(
            request,
            "error.html",
            None,
            status_code=404,
            title="Not found",
            message="This change request does not exist.",
        )

    @app.middleware("http")
    async def _security_headers(request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        if request.url.path.startswith(PREFIX):
            response.headers.update(security.SECURITY_HEADERS)
            if request.url.path.startswith(f"{PREFIX}/static/"):
                response.headers["Cache-Control"] = "public, max-age=3600"
        return response
