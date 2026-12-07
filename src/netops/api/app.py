"""FastAPI application factory. It receives ready-made dependencies: it never builds
adapters itself (that is the job of the composition root, netops.bootstrap)."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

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
    docs: bool = True,
) -> FastAPI:
    """`docs=False` hides Swagger UI, ReDoc and openapi.json (the contract stays in docs/api)."""
    app = FastAPI(
        title="NetOps Self-Service Platform API",
        version="1.0.0",
        summary="Request, approve and follow network changes in self-service.",
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.service = service
    app.state.authenticator = authenticator
    app.state.readiness = readiness
    register_problem_handlers(app)
    app.include_router(change_requests.router)
    app.include_router(health.router)
    register_portal(app)

    @app.get("/", include_in_schema=False)
    def front_door() -> RedirectResponse:
        # People type the bare host name: send them to the portal.
        return RedirectResponse("/portal")

    return app
