"""Temporal worker: runs NetworkChangeWorkflow and its activities.

Run with `make worker`. Credentials (database, later cloud) are read at start-up:
restart the worker after rotating them.
"""

from __future__ import annotations

import asyncio
import logging
import signal
from concurrent.futures import ThreadPoolExecutor

from temporalio.client import Client
from temporalio.worker import Worker

from netops.bootstrap import build_execution_service, connect
from netops.infrastructure.config import TemporalSettings
from netops.workflows.activities import ChangeActivities
from netops.workflows.network_change import NetworkChangeWorkflow

log = logging.getLogger("netops.worker")


async def run_worker(settings: TemporalSettings) -> None:
    client = await Client.connect(settings.address, namespace=settings.namespace)
    activities = ChangeActivities(build_execution_service(connect()))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):  # Kubernetes sends SIGTERM before killing
        loop.add_signal_handler(sig, stop.set)

    with ThreadPoolExecutor(max_workers=settings.activity_threads) as executor:
        async with Worker(
            client,
            task_queue=settings.task_queue,
            workflows=[NetworkChangeWorkflow],
            activities=activities.all(),
            activity_executor=executor,
        ):
            log.info("worker started on task queue %s", settings.task_queue)
            await stop.wait()
            log.info("shutting down: finishing running activities")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(run_worker(TemporalSettings()))


if __name__ == "__main__":
    main()
