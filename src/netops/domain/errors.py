"""Errors raised by the domain when a business rule is broken."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from netops.domain.change_request.status import ChangeRequestStatus


class DomainError(Exception):
    """Base class for every business rule violation raised by the domain."""


class InvalidValueError(DomainError, ValueError):
    """A value object or an entity received a value that breaks its invariants."""


class InvalidTransitionError(DomainError):
    """A change request was asked to move to a status its lifecycle does not allow."""

    def __init__(self, current: ChangeRequestStatus, target: ChangeRequestStatus) -> None:
        self.current = current
        self.target = target
        super().__init__(f"cannot move a change request from '{current}' to '{target}'")


class SegregationOfDutiesError(DomainError):
    """The same person tried to both request and decide on a change (four-eyes principle)."""
