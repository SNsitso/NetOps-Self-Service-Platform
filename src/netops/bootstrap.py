"""Composition root: the only place that builds adapters and plugs them into the ports.

Run with: uvicorn --factory netops.bootstrap:create_app
"""

from __future__ import annotations

from fastapi import FastAPI

from netops.api.app import create_app as create_api
from netops.application.change_requests import ChangeRequestService
from netops.application.identity import Principal
from netops.domain.change_request.policy import ChangePolicy
from netops.infrastructure.clock import SystemClock
from netops.infrastructure.config import DatabaseSettings
from netops.infrastructure.db.engine import database_is_ready, make_engine, make_session_factory
from netops.infrastructure.db.unit_of_work import SqlUnitOfWork


class DenyAllAuthenticator:
    """Secure default while no API key store is configured: every key is refused."""

    def authenticate(self, api_key: str) -> Principal | None:
        return None


def create_app() -> FastAPI:
    settings = DatabaseSettings()  # type: ignore[call-arg]  # password comes from the env
    engine = make_engine(settings.url)
    session_factory = make_session_factory(engine)
    service = ChangeRequestService(
        uow=lambda: SqlUnitOfWork(session_factory),
        clock=SystemClock(),
        policy=ChangePolicy(),
    )
    return create_api(
        service=service,
        authenticator=DenyAllAuthenticator(),
        readiness=lambda: database_is_ready(engine),
    )
