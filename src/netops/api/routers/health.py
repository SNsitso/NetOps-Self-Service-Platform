"""Kubernetes probes. Public: they reveal nothing but "up" or "down"."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from netops.api.problems import PROBLEM_JSON, problem_response
from netops.api.schemas import Health, Problem

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live", operation_id="liveness", summary="The process is running")
def liveness() -> Health:
    return Health()


@router.get(
    "/ready",
    operation_id="readiness",
    summary="The process can serve traffic (database reachable)",
    response_model=Health,
    responses={503: {"model": Problem, "content": {PROBLEM_JSON: {}}, "description": "Problem"}},
)
def readiness(request: Request) -> Health | JSONResponse:
    is_ready: Callable[[], bool] = request.app.state.readiness
    if not is_ready():
        return problem_response(503, "not-ready", "A dependency is unavailable")
    return Health()
