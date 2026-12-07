"""/api/v1/change-requests: see docs/api/openapi.yaml."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Body, Query, Request, Response
from fastapi.responses import JSONResponse

from netops.api.dependencies import CurrentPrincipal, Service
from netops.api.problems import PROBLEM_JSON, policy_violation
from netops.api.schemas import (
    ApprovalDecision,
    ChangeRequestCreate,
    ChangeRequestOut,
    ChangeRequestPage,
    Problem,
    Reason,
    WorkflowProgressOut,
)
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeTarget


def problems(*codes: int) -> dict[int | str, dict[str, Any]]:
    """Document error responses as Problem Details in the generated OpenAPI."""
    return {
        code: {"model": Problem, "content": {PROBLEM_JSON: {}}, "description": "Problem"}
        for code in codes
    }


router = APIRouter(prefix="/api/v1/change-requests", tags=["change-requests"])
TargetKind = Annotated[str | None, Query(pattern="^(firewall_rule|dns_record|lb_backend)$")]


@router.post(
    "",
    operation_id="submitChangeRequest",
    summary="Submit a network change",
    status_code=201,
    response_model=ChangeRequestOut,
    responses=problems(401, 403, 422),
)
def submit_change_request(
    body: ChangeRequestCreate,
    principal: CurrentPrincipal,
    service: Service,
    request: Request,
    response: Response,
) -> ChangeRequestOut | JSONResponse:
    target: ChangeTarget = body.target.to_domain()
    change_request = service.submit(
        principal, action=body.action, target=target, justification=body.justification
    )
    location = f"{request.url.path}/{change_request.id}"
    if change_request.violations:
        return policy_violation(change_request, instance=location)
    response.headers["Location"] = location
    return ChangeRequestOut.from_domain(change_request)


@router.get(
    "",
    operation_id="listChangeRequests",
    summary="List change requests",
    response_model=ChangeRequestPage,
    responses=problems(401, 422),
)
def list_change_requests(
    principal: CurrentPrincipal,
    service: Service,
    status: ChangeRequestStatus | None = None,
    kind: TargetKind = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ChangeRequestPage:
    page = service.search(status=status, kind=kind, limit=limit, offset=offset)
    return ChangeRequestPage.from_page(page, limit=limit, offset=offset)


@router.get(
    "/{change_request_id}",
    operation_id="getChangeRequest",
    summary="Get one change request with its full history",
    response_model=ChangeRequestOut,
    responses=problems(401, 404, 422),
)
def get_change_request(
    change_request_id: UUID, principal: CurrentPrincipal, service: Service
) -> ChangeRequestOut:
    return ChangeRequestOut.from_domain(service.get(change_request_id))


@router.get(
    "/{change_request_id}/progress",
    operation_id="getChangeRequestProgress",
    summary="Where the change is in its workflow",
    response_model=WorkflowProgressOut,
    responses=problems(401, 404, 422, 503),
)
def get_change_request_progress(
    change_request_id: UUID, principal: CurrentPrincipal, service: Service
) -> WorkflowProgressOut:
    progress = service.progress(change_request_id)
    return WorkflowProgressOut.model_validate(progress, from_attributes=True)


@router.post(
    "/{change_request_id}/approve",
    operation_id="approveChangeRequest",
    summary="Approve a planned change",
    response_model=ChangeRequestOut,
    responses=problems(401, 403, 404, 409, 422),
)
def approve_change_request(
    change_request_id: UUID,
    principal: CurrentPrincipal,
    service: Service,
    body: Annotated[ApprovalDecision | None, Body()] = None,
) -> ChangeRequestOut:
    comment = body.comment if body else None
    return ChangeRequestOut.from_domain(
        service.approve(principal, change_request_id, comment=comment)
    )


@router.post(
    "/{change_request_id}/reject",
    operation_id="rejectChangeRequest",
    summary="Reject a planned change",
    response_model=ChangeRequestOut,
    responses=problems(401, 403, 404, 409, 422),
)
def reject_change_request(
    change_request_id: UUID, body: Reason, principal: CurrentPrincipal, service: Service
) -> ChangeRequestOut:
    return ChangeRequestOut.from_domain(
        service.reject(principal, change_request_id, reason=body.reason)
    )


@router.post(
    "/{change_request_id}/cancel",
    operation_id="cancelChangeRequest",
    summary="Cancel a change that has not started yet",
    response_model=ChangeRequestOut,
    responses=problems(401, 403, 404, 409, 422),
)
def cancel_change_request(
    change_request_id: UUID, body: Reason, principal: CurrentPrincipal, service: Service
) -> ChangeRequestOut:
    return ChangeRequestOut.from_domain(
        service.cancel(principal, change_request_id, reason=body.reason)
    )
