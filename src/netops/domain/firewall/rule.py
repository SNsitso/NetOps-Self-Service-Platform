"""Firewall bounded context: a rule in a security group."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar

from netops.domain.errors import InvalidValueError
from netops.domain.shared.network import Cidr, PortRange, Protocol

# Lowercase, digits and hyphens, 3 to 63 characters, starting with a letter.
SECURITY_GROUP_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,61}[a-z0-9]$")
DESCRIPTION_MAX_LENGTH = 255


class Direction(StrEnum):
    INGRESS = "ingress"
    EGRESS = "egress"


@dataclass(frozen=True, slots=True)
class FirewallRule:
    """Allow `protocol`/`ports` between the security group and `peer` in one direction."""

    KIND: ClassVar[str] = "firewall_rule"

    security_group: str
    direction: Direction
    protocol: Protocol
    ports: PortRange | None
    peer: Cidr
    description: str = ""

    def __post_init__(self) -> None:
        if not SECURITY_GROUP_PATTERN.fullmatch(self.security_group):
            raise InvalidValueError(
                f"invalid security group name '{self.security_group}': use 3-63 lowercase "
                "letters, digits or hyphens, starting with a letter"
            )
        if self.protocol.uses_ports and self.ports is None:
            raise InvalidValueError(f"ports are required for protocol {self.protocol}")
        if not self.protocol.uses_ports and self.ports is not None:
            raise InvalidValueError(f"ports must not be set for protocol {self.protocol}")
        if len(self.description) > DESCRIPTION_MAX_LENGTH or not self.description.isprintable():
            raise InvalidValueError(
                f"description must be a single printable line of at most "
                f"{DESCRIPTION_MAX_LENGTH} characters"
            )

    @property
    def is_world_open(self) -> bool:
        return self.peer.is_any

    @property
    def resource_key(self) -> tuple[str, ...]:
        """Identifies the rule itself; two requests with the same key target the same rule."""
        return (
            self.security_group,
            self.direction,
            self.protocol,
            str(self.ports) if self.ports else "-",
            str(self.peer),
        )
