"""The Temporal client adapter reports an unreachable server as unavailable, never hangs."""

import uuid
from collections.abc import Iterator
from datetime import timedelta

import pytest

from netops.application.errors import UnavailableError
from netops.infrastructure.temporal import TemporalOrchestrator


@pytest.fixture
def unreachable() -> Iterator[TemporalOrchestrator]:
    orchestrator = TemporalOrchestrator(
        address="127.0.0.1:1",
        namespace="default",
        task_queue="nowhere",
        approval_timeout=timedelta(hours=1),
    )
    yield orchestrator
    orchestrator.close()


def test_an_unreachable_workflow_engine_is_reported_as_unavailable(
    unreachable: TemporalOrchestrator,
) -> None:
    with pytest.raises(UnavailableError):
        unreachable.start(uuid.uuid4())
    with pytest.raises(UnavailableError):
        unreachable.progress(uuid.uuid4())
