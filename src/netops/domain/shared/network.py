"""Network value objects shared by every bounded context (shared kernel).

Value objects are immutable and compared by value. They validate themselves on creation, so an
instance that exists is always valid: the rest of the code never re-checks a port or a CIDR.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network, ip_network

from netops.domain.errors import InvalidValueError

type IPAddress = IPv4Address | IPv6Address
type IPNetwork = IPv4Network | IPv6Network

MIN_PORT = 1
MAX_PORT = 65535


@dataclass(frozen=True, slots=True)
class Cidr:
    """An IPv4 or IPv6 network in CIDR notation, with its host bits cleared."""

    network: IPNetwork

    @classmethod
    def parse(cls, value: str) -> Cidr:
        raw = value.strip()
        if "/" not in raw:
            raise InvalidValueError(f"CIDR '{value}' must include a prefix length, e.g. /32")
        try:
            network = ip_network(raw, strict=True)
        except ValueError as exc:
            raise InvalidValueError(f"invalid CIDR '{value}': {exc}") from exc
        return cls(network)

    @property
    def version(self) -> int:
        return self.network.version

    @property
    def prefix_length(self) -> int:
        return self.network.prefixlen

    @property
    def is_any(self) -> bool:
        """True for 0.0.0.0/0 and ::/0: the whole internet."""
        return self.network.prefixlen == 0

    @property
    def is_private(self) -> bool:
        return self.network.is_private

    def overlaps(self, other: Cidr) -> bool:
        if self.version != other.version:
            return False
        return self.network.overlaps(other.network)

    def contains(self, other: Cidr) -> bool:
        if self.version != other.version:
            return False
        return other.network.subnet_of(self.network)  # type: ignore[arg-type]

    def __str__(self) -> str:
        return str(self.network)


@dataclass(frozen=True, slots=True, order=True)
class Port:
    """A TCP or UDP port number (1-65535)."""

    number: int

    def __post_init__(self) -> None:
        # bool is a subclass of int: Port(True) must not silently become port 1
        if isinstance(self.number, bool) or not MIN_PORT <= self.number <= MAX_PORT:
            raise InvalidValueError(
                f"port must be between {MIN_PORT} and {MAX_PORT}, got {self.number!r}"
            )

    def __str__(self) -> str:
        return str(self.number)


@dataclass(frozen=True, slots=True)
class PortRange:
    """An inclusive range of ports, e.g. 443 or 8000-8080."""

    first: Port
    last: Port

    def __post_init__(self) -> None:
        if self.first > self.last:
            raise InvalidValueError(f"invalid port range {self.first}-{self.last}: first > last")

    @classmethod
    def single(cls, number: int) -> PortRange:
        port = Port(number)
        return cls(port, port)

    @classmethod
    def parse(cls, value: str) -> PortRange:
        parts = value.strip().split("-")
        if len(parts) not in (1, 2) or not all(p.strip().isdigit() for p in parts):
            raise InvalidValueError(f"invalid port range '{value}', expected '443' or '8000-8080'")
        numbers = [int(p) for p in parts]
        return cls(Port(numbers[0]), Port(numbers[-1]))

    @property
    def is_single(self) -> bool:
        return self.first == self.last

    @property
    def size(self) -> int:
        return self.last.number - self.first.number + 1

    def contains(self, number: int) -> bool:
        return self.first.number <= number <= self.last.number

    def overlaps(self, other: PortRange) -> bool:
        return self.first <= other.last and other.first <= self.last

    def __str__(self) -> str:
        return str(self.first) if self.is_single else f"{self.first}-{self.last}"


class Protocol(StrEnum):
    TCP = "tcp"
    UDP = "udp"
    ICMP = "icmp"
    ALL = "all"

    @property
    def uses_ports(self) -> bool:
        return self in (Protocol.TCP, Protocol.UDP)
