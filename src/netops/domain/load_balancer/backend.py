"""Load balancer bounded context: a backend (IP target) registered in a target group."""

from __future__ import annotations

import re
from dataclasses import dataclass
from ipaddress import ip_address
from typing import ClassVar

from netops.domain.errors import InvalidValueError
from netops.domain.shared.network import IPAddress, Port

# AWS target group naming: 1-32 letters, digits or hyphens, not starting or ending with a hyphen.
TARGET_GROUP_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,30}[A-Za-z0-9])?$")


@dataclass(frozen=True, slots=True)
class LbBackend:
    """Send traffic of `target_group` to `address`:`port`."""

    KIND: ClassVar[str] = "lb_backend"

    target_group: str
    address: IPAddress
    port: Port

    def __post_init__(self) -> None:
        if not TARGET_GROUP_PATTERN.fullmatch(self.target_group):
            raise InvalidValueError(
                f"invalid target group name '{self.target_group}': use 1-32 letters, digits "
                "or hyphens, not starting or ending with a hyphen"
            )

    @classmethod
    def of(cls, target_group: str, address: str, port: int) -> LbBackend:
        try:
            parsed = ip_address(address.strip())
        except ValueError as exc:
            raise InvalidValueError(f"invalid backend address '{address}': {exc}") from exc
        return cls(target_group=target_group, address=parsed, port=Port(port))

    @property
    def resource_key(self) -> tuple[str | int, ...]:
        return (self.target_group, str(self.address), self.port.number)
