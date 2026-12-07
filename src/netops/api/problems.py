"""Every error leaves the API as application/problem+json (RFC 9457)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from netops.api.schemas import FieldError, Problem, ViolationOut
from netops.application.errors import (
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    UnavailableError,
)
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.errors import (
    InvalidTransitionError,
    InvalidValueError,
    SegregationOfDutiesError,
)

PROBLEM_JSON = "application/problem+json"
PROBLEM_BASE = "/problems/"


class AuthenticationError(Exception):
    """No API key, or an unknown one."""


def problem_response(
    status: int,
    slug: str,
    title: str,
    detail: str | None = None,
    *,
    instance: str | None = None,
    headers: dict[str, str] | None = None,
    **extensions: Any,
) -> JSONResponse:
    body = Problem(
        type=PROBLEM_BASE + slug,
        title=title,
        status=status,
        detail=detail,
        instance=instance,
        **extensions,
    )
    return JSONResponse(
        body.model_dump(mode="json", exclude_none=True),
        status_code=status,
        media_type=PROBLEM_JSON,
        headers=headers,
    )


def policy_violation(change_request: ChangeRequest, *, instance: str) -> JSONResponse:
    return problem_response(
        422,
        "policy-violation",
        "The change breaks the network policy",
        f"{len(change_request.violations)} rule(s) broken; fix them and submit a new request",
        instance=instance,
        change_request_id=change_request.id,
        violations=[ViolationOut.from_domain(v) for v in change_request.violations],
    )


def register_problem_handlers(app: FastAPI) -> None:
    def path(request: Request) -> str:
        return request.url.path

    @app.exception_handler(RequestValidationError)
    def _invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            FieldError(
                field=".".join(str(p) for p in err["loc"] if p != "body"),
                message=err["msg"],
            )
            for err in exc.errors()
        ]
        return problem_response(
            422,
            "validation-error",
            "The request is not valid",
            instance=path(request),
            errors=errors,
        )

    @app.exception_handler(InvalidValueError)
    def _invalid_value(request: Request, exc: InvalidValueError) -> JSONResponse:
        return problem_response(
            422, "validation-error", "The request is not valid", str(exc), instance=path(request)
        )

    @app.exception_handler(AuthenticationError)
    def _unauthenticated(request: Request, exc: AuthenticationError) -> JSONResponse:
        return problem_response(
            401,
            "unauthenticated",
            "Authentication required",
            "send a valid API key in the X-API-Key header",
            instance=path(request),
            headers={"WWW-Authenticate": "ApiKey"},
        )

    @app.exception_handler(PermissionDeniedError)
    def _forbidden(request: Request, exc: PermissionDeniedError) -> JSONResponse:
        return problem_response(403, "forbidden", "Not allowed", str(exc), instance=path(request))

    @app.exception_handler(SegregationOfDutiesError)
    def _four_eyes(request: Request, exc: SegregationOfDutiesError) -> JSONResponse:
        return problem_response(
            403, "segregation-of-duties", "Four-eyes principle", str(exc), instance=path(request)
        )

    @app.exception_handler(NotFoundError)
    def _not_found(request: Request, exc: NotFoundError) -> JSONResponse:
        return problem_response(404, "not-found", "Not found", str(exc), instance=path(request))

    @app.exception_handler(InvalidTransitionError)
    def _bad_status(request: Request, exc: InvalidTransitionError) -> JSONResponse:
        return problem_response(
            409,
            "invalid-status",
            "Not possible in the current status",
            str(exc),
            instance=path(request),
        )

    @app.exception_handler(ConflictError)
    def _conflict(request: Request, exc: ConflictError) -> JSONResponse:
        return problem_response(409, "conflict", "Conflict", str(exc), instance=path(request))

    @app.exception_handler(UnavailableError)
    def _unavailable(request: Request, exc: UnavailableError) -> JSONResponse:
        return problem_response(
            503, "unavailable", "A dependency is unavailable", str(exc), instance=path(request)
        )

    @app.exception_handler(StarletteHTTPException)
    def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # Unknown routes (404), wrong methods (405)... in the same format.
        return problem_response(
            exc.status_code, "http-error", str(exc.detail), instance=path(request)
        )
