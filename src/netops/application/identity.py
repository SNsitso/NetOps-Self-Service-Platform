"""Who is calling, and what they are allowed to do."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from netops.application.errors import PermissionDeniedError


class Role(StrEnum):
    REQUESTER = "requester"
    APPROVER = "approver"


@dataclass(frozen=True, slots=True)
class Principal:
    """An authenticated person. `name` is what the audit trail records."""

    name: str
    roles: frozenset[Role]

    def has(self, role: Role) -> bool:
        return role in self.roles

    def require(self, role: Role) -> None:
        if not self.has(role):
            raise PermissionDeniedError(f"the '{role}' role is required")
