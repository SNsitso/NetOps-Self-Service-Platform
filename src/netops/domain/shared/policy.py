"""Policy building blocks shared by every bounded context."""

from __future__ import annotations

from dataclasses import dataclass

from netops.domain.errors import InvalidValueError


@dataclass(frozen=True, slots=True)
class Violation:
    """One broken rule: a stable `code` (e.g. FW-001) for machines, a `message` for humans."""

    code: str
    message: str

    def __post_init__(self) -> None:
        if not self.code.strip() or not self.message.strip():
            raise InvalidValueError("a violation needs a code and a message")

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"
