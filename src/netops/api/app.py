"""FastAPI application factory. It receives ready-made dependencies: it never builds
adapters itself (that is the job of the composition root, netops.bootstrap)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI

from netops.api.portal.routes import register_portal
from netops.api.problems import register_problem_handlers
from netops.api.routers import change_requests, health
from netops.application.change_requests import ChangeRequestService
from netops.application.ports import Authenticator


def create_app(
    *,
    service: ChangeRequestService,
    authenticator: Authenticator,
    readiness: Callable[[], bool],
) -> FastAPI:
    app = FastAPI(
        title="NetOps Self-Service Platform API",
        version="1.0.0",
        summary="Request, approve and follow network changes in self-service.",
    )
    app.state.service = service
    app.state.authenticator = authenticator
    app.state.readiness = readiness
    register_problem_handlers(app)
    app.include_router(change_requests.router)
    app.include_router(health.router)
    register_portal(app)
    return app
