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
from netops.application.ports import NetworkInventory, NetworkProvisioner
from netops.domain.change_request.policy import ChangePolicy
from netops.infrastructure.clock import SystemClock
from netops.infrastructure.config import (
    ApiSettings,
    DatabaseSettings,
    NetBoxSettings,
    ProvisionerSettings,
    TemporalSettings,
    TerraformSettings,
)
from netops.infrastructure.db.api_key_store import SqlApiKeyStore
from netops.infrastructure.db.engine import database_is_ready, make_engine, make_session_factory
from netops.infrastructure.db.unit_of_work import SqlUnitOfWork
from netops.infrastructure.inventory.netbox import NetBoxInventory
from netops.infrastructure.notifications import LoggingNotifier
from netops.infrastructure.provisioning.fake import FakeNetworkProvisioner
from netops.infrastructure.provisioning.terraform import (
    StateBackend,
    TerraformNetworkProvisioner,
    WorkspaceSettings,
)
from netops.infrastructure.provisioning.terraform.runner import environment, subprocess_runner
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


def build_provisioner(
    choice: ProvisionerSettings | None = None, terraform: TerraformSettings | None = None
) -> NetworkProvisioner:
    if (choice or ProvisionerSettings()).provisioner == "fake":
        return FakeNetworkProvisioner()
    tf = terraform or TerraformSettings()
    tf.plugin_cache_dir.mkdir(parents=True, exist_ok=True)
    settings = WorkspaceSettings(
        modules_dir=tf.modules_dir,
        lock_file=tf.lock_file,
        aws_region=tf.aws_region,
        state=StateBackend(
            bucket=tf.state_bucket,
            region=tf.state_region or tf.aws_region,
            local_dir=tf.state_dir,
            foundation_key=tf.foundation_state_key,
            foundation_local_path=tf.foundation_state_path,
        ),
    )
    run = subprocess_runner(
        tf.binary,
        timeout_seconds=tf.timeout_seconds,
        env=environment(plugin_cache=tf.plugin_cache_dir),  # read once: restart after rotation
    )
    return TerraformNetworkProvisioner(settings, run, work_dir=tf.work_dir)


def build_inventory(settings: NetBoxSettings | None = None) -> NetworkInventory | None:
    settings = settings or NetBoxSettings()
    if not settings.url:
        return None
    if settings.token is None:
        raise ValueError("NETOPS_NETBOX_URL is set: NETOPS_NETBOX_TOKEN is required too")
    return NetBoxInventory.connect(
        settings.url,
        settings.token.get_secret_value(),
        timeout_seconds=settings.timeout_seconds,
        verify_tls=settings.verify_tls,
    )


def build_execution_service(
    db: Database,
    provisioner: NetworkProvisioner | None = None,
    inventory: NetworkInventory | None = None,
) -> ChangeExecutionService:
    return ChangeExecutionService(
        uow=lambda: SqlUnitOfWork(db.sessions),
        clock=SystemClock(),
        provisioner=provisioner or build_provisioner(),
        notifier=LoggingNotifier(),
        inventory=inventory or build_inventory(),
    )


def create_app() -> FastAPI:
    db = connect()
    return create_api(
        service=build_change_request_service(db),
        authenticator=build_api_key_service(db),
        readiness=lambda: database_is_ready(db.engine),
        docs=ApiSettings().docs,
    )
