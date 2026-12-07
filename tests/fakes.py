"""In-memory adapters for the application ports: fast tests with no database."""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address, ip_network
from types import TracebackType
from typing import Self
from uuid import UUID

from netops.application.api_keys import ApiKeyRecord
from netops.application.errors import UnavailableError
from netops.application.identity import Principal, Role
from netops.application.orchestration import WorkflowProgress
from netops.application.ports import InventoryAddress, Page
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeTarget
from netops.domain.shared.network import IPAddress, IPNetwork

T0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
PLAN = "Plan: 1 to add, 0 to change, 0 to destroy."

ALICE = Principal("alice", frozenset({Role.REQUESTER}))
BOB = Principal("bob", frozenset({Role.APPROVER}))
CAROL = Principal("carol", frozenset({Role.REQUESTER}))
NOBODY = Principal("nobody", frozenset())
DAVE = Principal("dave", frozenset({Role.REQUESTER, Role.APPROVER}))


class FixedClock:
    def __init__(self, at: datetime = T0) -> None:
        self.at = at

    def now(self) -> datetime:
        return self.at

    def advance(self, **kwargs: float) -> None:
        self.at += timedelta(**kwargs)


class InMemoryChangeRequestRepository:
    def __init__(self) -> None:
        self.rows: dict[UUID, ChangeRequest] = {}

    def add(self, change_request: ChangeRequest) -> None:
        self.rows[change_request.id] = change_request

    def get(self, change_request_id: UUID) -> ChangeRequest | None:
        found = self.rows.get(change_request_id)
        return copy.deepcopy(found)  # like a database: callers get their own copy

    def save(self, change_request: ChangeRequest) -> None:
        self.rows[change_request.id] = change_request

    def search(
        self,
        *,
        status: ChangeRequestStatus | None,
        kind: str | None,
        limit: int,
        offset: int,
        requester: str | None = None,
    ) -> Page:
        matching = [
            cr
            for cr in sorted(self.rows.values(), key=lambda cr: cr.created_at, reverse=True)
            if (status is None or cr.status is status)
            and (kind is None or cr.kind == kind)
            and (requester is None or cr.requester == requester)
        ]
        return Page(items=tuple(matching[offset : offset + limit]), total=len(matching))

    def find_active_for(self, target: ChangeTarget) -> list[ChangeRequest]:
        return [
            cr
            for cr in self.rows.values()
            if not cr.status.is_terminal
            and cr.kind == target.KIND
            and cr.target.resource_key == target.resource_key
        ]


class InMemoryUnitOfWork:
    """Shared store; `committed` counts commits so tests can check transactions."""

    def __init__(self) -> None:
        self.change_requests = InMemoryChangeRequestRepository()
        self.committed = 0
        self._snapshot: dict[UUID, ChangeRequest] = {}

    def __call__(self) -> Self:
        return self

    def __enter__(self) -> Self:
        self._snapshot = dict(self.change_requests.rows)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if exc_type is not None:  # roll back
            self.change_requests.rows = self._snapshot

    def commit(self) -> None:
        self._snapshot = dict(self.change_requests.rows)
        self.committed += 1


class FakeAuthenticator:
    def __init__(self, keys: dict[str, Principal] | None = None) -> None:
        self.keys = keys or {
            "alice-key": ALICE,
            "bob-key": BOB,
            "carol-key": CAROL,
            "nobody-key": NOBODY,
            "dave-key": DAVE,
        }

    def authenticate(self, api_key: str) -> Principal | None:
        return self.keys.get(api_key)


class InMemoryApiKeyStore:
    def __init__(self) -> None:
        self.records: dict[str, ApiKeyRecord] = {}

    def add(self, record: ApiKeyRecord) -> None:
        self.records[record.key_id] = record

    def find(self, key_id: str) -> ApiKeyRecord | None:
        return self.records.get(key_id)

    def revoke(self, key_id: str, *, at: datetime) -> bool:
        record = self.records.get(key_id)
        if record is None:
            return False
        if record.revoked_at is None:
            self.records[key_id] = replace(record, revoked_at=at)
        return True

    def all(self) -> list[ApiKeyRecord]:
        return list(self.records.values())


class RecordingNotifier:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    def notify(self, change_request: ChangeRequest, message: str) -> None:
        self.sent.append((change_request.requester, message))


class FakeOrchestrator:
    """Records what the application asks of the workflow engine."""

    def __init__(self) -> None:
        self.started: list[UUID] = []
        self.signalled: list[UUID] = []
        self.progresses: dict[UUID, WorkflowProgress] = {}
        self.down = False

    def start(self, change_request_id: UUID) -> None:
        self._check()
        if change_request_id not in self.started:
            self.started.append(change_request_id)

    def decision_recorded(self, change_request_id: UUID) -> None:
        self._check()
        self.signalled.append(change_request_id)

    def progress(self, change_request_id: UUID) -> WorkflowProgress | None:
        self._check()
        return self.progresses.get(change_request_id)

    def _check(self) -> None:
        if self.down:
            raise UnavailableError("workflow engine unreachable")


class InMemoryInventory:
    """A tiny NetBox: prefixes, addresses with a name and a status, and a journal."""

    def __init__(self, *prefixes: str) -> None:
        self.prefixes: list[IPNetwork] = [ip_network(p) for p in prefixes]
        self.addresses: dict[IPAddress, InventoryAddress] = {}
        self.journal: list[tuple[IPAddress, str]] = []

    def add(self, address: str, *, dns_name: str = "", status: str = "active") -> None:
        ip = ip_address(address)
        self.addresses[ip] = InventoryAddress(ip, dns_name, status)

    def prefix_of(self, address: IPAddress) -> IPNetwork | None:
        matches = [p for p in self.prefixes if p.version == address.version and address in p]
        return max(matches, key=lambda p: p.prefixlen, default=None)

    def address(self, address: IPAddress) -> InventoryAddress | None:
        return self.addresses.get(address)

    def addresses_named(self, dns_name: str) -> list[InventoryAddress]:
        return [a for a in self.addresses.values() if a.dns_name == dns_name]

    def assign_dns_name(self, address: IPAddress, dns_name: str, *, note: str) -> None:
        known = self.addresses.get(address)
        if known is None or known.dns_name != dns_name:
            status = known.status if known else "active"
            self.addresses[address] = InventoryAddress(address, dns_name, status)
            self.journal.append((address, note))

    def release_dns_name(self, address: IPAddress, dns_name: str, *, note: str) -> None:
        known = self.addresses.get(address)
        if known is not None and known.dns_name == dns_name:
            self.addresses[address] = replace(known, dns_name="")
            self.journal.append((address, note))

    def annotate(self, address: IPAddress, note: str) -> None:
        if address in self.addresses and (address, note) not in self.journal:
            self.journal.append((address, note))
