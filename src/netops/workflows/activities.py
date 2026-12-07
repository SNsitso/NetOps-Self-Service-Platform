"""Temporal activities: thin wrappers that call the application use cases.

They are synchronous (the database layer is) and run in the worker's thread pool.
Names are explicit so that tests can replace an activity by another function of the same name.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from temporalio import activity

from netops.application.execution import ChangeExecutionService


class ChangeActivities:
    def __init__(self, execution: ChangeExecutionService) -> None:
        self._execution = execution

    @activity.defn(name="plan_change")
    def plan_change(self, change_request_id: str) -> str:
        return self._execution.plan(UUID(change_request_id))

    @activity.defn(name="resolve_decision")
    def resolve_decision(self, change_request_id: str) -> str:
        return self._execution.decision(UUID(change_request_id)).value

    @activity.defn(name="expire_if_undecided")
    def expire_if_undecided(self, change_request_id: str) -> str:
        return self._execution.expire_if_undecided(UUID(change_request_id)).value

    @activity.defn(name="apply_change")
    def apply_change(self, change_request_id: str) -> None:
        self._execution.apply(UUID(change_request_id))

    @activity.defn(name="verify_change")
    def verify_change(self, change_request_id: str) -> bool:
        return self._execution.verify(UUID(change_request_id))

    @activity.defn(name="complete_change")
    def complete_change(self, change_request_id: str) -> None:
        self._execution.complete(UUID(change_request_id))

    def all(self) -> list[Callable[..., Any]]:
        return [
            self.plan_change,
            self.resolve_decision,
            self.expire_if_undecided,
            self.apply_change,
            self.verify_change,
            self.complete_change,
        ]
