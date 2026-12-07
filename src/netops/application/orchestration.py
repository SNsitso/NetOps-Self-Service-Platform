"""What the API needs from the workflow engine, and the names both sides agree on.

The names live here, in the application layer, so that the Temporal client adapter
(infrastructure) and the workflow (workflows) share them without importing each other.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

WORKFLOW_TYPE = "NetworkChangeWorkflow"
DECISION_SIGNAL = "decision_recorded"
PROGRESS_QUERY = "progress"


def workflow_id(change_request_id: UUID | str) -> str:
    """One workflow per change request: starting it twice is impossible."""
    return f"change-request-{change_request_id}"


@dataclass(frozen=True, slots=True)
class WorkflowProgress:
    stage: str
    approval_deadline: datetime | None


class ChangeOrchestrator(Protocol):
    def start(self, change_request_id: UUID) -> None:
        """Start the workflow of a validated change. Starting it twice is a no-op."""
        ...

    def decision_recorded(self, change_request_id: UUID) -> None:
        """Wake the workflow up after a decision was recorded in the database (ADR-0006)."""
        ...

    def progress(self, change_request_id: UUID) -> WorkflowProgress | None:
        """Where the workflow is, or None if it does not exist."""
        ...
