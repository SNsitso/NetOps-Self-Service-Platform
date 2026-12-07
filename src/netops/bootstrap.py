"""Composition root: the only place that builds adapters and plugs them into the ports.

Run the API with: uvicorn --factory netops.bootstrap:create_app
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from fastapi import FastAPI
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from netops.api.app import create_app as create_api
from netops.application.api_keys import ApiKeyService
from netops.application.change_requests import ChangeRequestService
from netops.application.execution import ChangeExecutionService
from netops.application.orchestration import ChangeOrchestrator
from netops.application.ports import NetworkProvisioner
from netops.domain.change_request.policy import ChangePolicy
from netops.infrastructure.clock import SystemClock
from netops.infrastructure.config import ApiSettings, DatabaseSettings, TemporalSettings
from netops.infrastructure.db.api_key_store import SqlApiKeyStore
from netops.infrastructure.db.engine import database_is_ready, make_engine, make_session_factory
from netops.infrastructure.db.unit_of_work import SqlUnitOfWork
from netops.infrastructure.notifications import LoggingNotifier
from netops.infrastructure.provisioning.fake import FakeNetworkProvisioner
from netops.infrastructure.temporal import TemporalOrchestrator


@dataclass(frozen=True, slots=True)
class Database:
    engine: Engine
    sessions: sessionmaker[Session]


def connect() -> Database:
    settings = DatabaseSettings()  # type: ignore[call-arg]  # password comes from the env
    engine = make_engine(settings.url)
    return Database(engine=engine, sessions=make_session_factory(engine))


def build_api_key_service(db: Database) -> ApiKeyService:
    return ApiKeyService(store=SqlApiKeyStore(db.sessions), clock=SystemClock())


def build_orchestrator(settings: TemporalSettings | None = None) -> TemporalOrchestrator:
    settings = settings or TemporalSettings()
    return TemporalOrchestrator(
        address=settings.address,
        namespace=settings.namespace,
        task_queue=settings.task_queue,
        approval_timeout=timedelta(hours=settings.approval_timeout_hours),
    )


def build_change_request_service(
    db: Database, orchestrator: ChangeOrchestrator | None = None
) -> ChangeRequestService:
    return ChangeRequestService(
        uow=lambda: SqlUnitOfWork(db.sessions),
        clock=SystemClock(),
        policy=ChangePolicy(),
        orchestrator=orchestrator or build_orchestrator(),
    )


def build_execution_service(
    db: Database, provisioner: NetworkProvisioner | None = None
) -> ChangeExecutionService:
    # Fake network until the Terraform adapter exists (phase 3).
    return ChangeExecutionService(
        uow=lambda: SqlUnitOfWork(db.sessions),
        clock=SystemClock(),
        provisioner=provisioner or FakeNetworkProvisioner(),
        notifier=LoggingNotifier(),
    )


def create_app() -> FastAPI:
    db = connect()
    return create_api(
        service=build_change_request_service(db),
        authenticator=build_api_key_service(db),
        readiness=lambda: database_is_ready(db.engine),
        docs=ApiSettings().docs,
    )
