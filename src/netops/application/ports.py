"""Ports: what the application needs from the outside world, as interfaces.

Infrastructure adapters implement them (PostgreSQL, system clock...); tests use
in-memory fakes. The application never knows which one it is talking to.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from types import TracebackType
from typing import Protocol, Self
from uuid import UUID

from netops.application.identity import Principal
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeTarget
from netops.domain.shared.network import IPAddress, IPNetwork


@dataclass(frozen=True, slots=True)
class Page:
    items: tuple[ChangeRequest, ...]
    total: int


class ChangeRequestRepository(Protocol):
    def add(self, change_request: ChangeRequest) -> None: ...

    def get(self, change_request_id: UUID) -> ChangeRequest | None: ...

    def save(self, change_request: ChangeRequest) -> None:
        """Persist the new state of a change request loaded with `get`."""
        ...

    def search(
        self,
        *,
        status: ChangeRequestStatus | None,
        kind: str | None,
        limit: int,
        offset: int,
        requester: str | None = None,
    ) -> Page:
        """Newest first."""
        ...

    def find_active_for(self, target: ChangeTarget) -> list[ChangeRequest]:
        """Change requests on the same resource that are not in a terminal status."""
        ...


class UnitOfWork(Protocol):
    """One business transaction: everything is committed together, or nothing is."""

    @property
    def change_requests(self) -> ChangeRequestRepository: ...

    def __enter__(self) -> Self: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Roll back whatever was not committed."""
        ...

    def commit(self) -> None: ...


class Clock(Protocol):
    def now(self) -> datetime:
        """The current time, timezone-aware."""
        ...


class Authenticator(Protocol):
    def authenticate(self, api_key: str) -> Principal | None:
        """The owner of `api_key`, or None if the key is unknown or revoked."""
        ...


class NetworkProvisioner(Protocol):
    """Carries out a change on the network (Terraform in production).

    Raises ProvisioningError when the network refuses the change.
    """

    def plan(self, change_request: ChangeRequest) -> str:
        """Human-readable description of what will change, shown to the approver."""
        ...

    def apply(self, change_request: ChangeRequest) -> None: ...

    def verify(self, change_request: ChangeRequest) -> bool:
        """True when the change works as intended (connectivity, DNS resolution...)."""
        ...

    def rollback(self, change_request: ChangeRequest) -> None:
        """Restore the state that existed before `apply`."""
        ...


class Notifier(Protocol):
    """Tells the requester how their change ended (log, e-mail, chat...)."""

    def notify(self, change_request: ChangeRequest, message: str) -> None: ...


@dataclass(frozen=True, slots=True)
class InventoryAddress:
    """An IP address as the source of truth knows it."""

    address: IPAddress
    dns_name: str  # "" when the address has no name
    status: str  # NetBox status: active, reserved, deprecated, dhcp, slaac...


class NetworkInventory(Protocol):
    """The source of truth for IP addresses and names (NetBox, ADR-0011).

    Read before a change is planned (is this address known?), written after it is completed
    (this name now points here). Raises InventoryError.
    """

    def prefix_of(self, address: IPAddress) -> IPNetwork | None:
        """The most specific prefix that contains `address`, or None if none does."""
        ...

    def address(self, address: IPAddress) -> InventoryAddress | None: ...

    def addresses_named(self, dns_name: str) -> list[InventoryAddress]: ...

    def assign_dns_name(self, address: IPAddress, dns_name: str, *, note: str) -> None:
        """Give `address` the name `dns_name`, creating the address if it is not recorded."""
        ...

    def release_dns_name(self, address: IPAddress, dns_name: str, *, note: str) -> None:
        """Remove `dns_name` from `address` if it still has it; the address itself stays."""
        ...

    def annotate(self, address: IPAddress, note: str) -> None:
        """Add a note to the history of `address` (NetBox journal), if it is recorded."""
        ...
