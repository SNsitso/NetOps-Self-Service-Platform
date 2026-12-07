"""Temporal client adapter for the ChangeOrchestrator port.

The application and the API are synchronous; the Temporal client is asynchronous. The
adapter runs its own event loop in a background thread and submits coroutines to it, so
it works the same from an API request thread, the CLI or a test.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Coroutine
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from temporalio.client import Client, WorkflowHandle
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.service import RPCError, RPCStatusCode

from netops.application.errors import UnavailableError
from netops.application.orchestration import (
    DECISION_SIGNAL,
    PROGRESS_QUERY,
    WORKFLOW_TYPE,
    WorkflowProgress,
    workflow_id,
)

CALL_TIMEOUT = 10.0  # seconds; an API request must not hang on the workflow engine


class TemporalOrchestrator:
    def __init__(
        self,
        *,
        address: str,
        namespace: str,
        task_queue: str,
        approval_timeout: timedelta,
    ) -> None:
        self._address = address
        self._namespace = namespace
        self._task_queue = task_queue
        self._approval_timeout = approval_timeout
        self._client: Client | None = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="temporal-client", daemon=True
        )
        self._thread.start()

    def start(self, change_request_id: UUID) -> None:
        async def start() -> None:
            client = await self._connect()
            await client.start_workflow(
                WORKFLOW_TYPE,
                {
                    "change_request_id": str(change_request_id),
                    "approval_timeout_seconds": int(self._approval_timeout.total_seconds()),
                },
                id=workflow_id(change_request_id),
                task_queue=self._task_queue,
                # Idempotent: starting a running workflow again returns the existing one,
                # and a finished change is never carried out twice.
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
            )

        self._call(start())

    def decision_recorded(self, change_request_id: UUID) -> None:
        async def signal() -> None:
            await (await self._handle(change_request_id)).signal(DECISION_SIGNAL)

        self._call(signal())

    def progress(self, change_request_id: UUID) -> WorkflowProgress | None:
        async def query() -> WorkflowProgress | None:
            try:
                raw: dict[str, Any] = await (await self._handle(change_request_id)).query(
                    PROGRESS_QUERY
                )
            except RPCError as exc:
                if exc.status is RPCStatusCode.NOT_FOUND:
                    return None
                raise
            deadline = raw.get("approval_deadline")
            return WorkflowProgress(
                stage=raw["stage"],
                approval_deadline=datetime.fromisoformat(deadline) if deadline else None,
            )

        return self._call(query())

    def close(self) -> None:
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)

    async def _connect(self) -> Client:
        # Connected lazily: the API starts even if Temporal is not up yet.
        if self._client is None:
            self._client = await Client.connect(self._address, namespace=self._namespace)
        return self._client

    async def _handle(self, change_request_id: UUID) -> WorkflowHandle[Any, Any]:
        return (await self._connect()).get_workflow_handle(workflow_id(change_request_id))

    def _call[T](self, coroutine: Coroutine[Any, Any, T]) -> T:
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        try:
            return future.result(timeout=CALL_TIMEOUT)
        except (RPCError, RuntimeError, TimeoutError, OSError) as exc:
            future.cancel()
            raise UnavailableError(f"workflow engine unavailable: {exc}") from exc
