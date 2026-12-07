"""The source of truth (NetBox) around a change: checked before the plan, updated after.

Before planning, a change must agree with what the inventory knows (rules INV-xxx below):
the platform does not point a name at an unknown address or send traffic to an unknown host.
After completion, the inventory is told what changed, so it stays the source of truth
instead of drifting away from the network (ADR-0011).

Only creations are checked: a deletion must always be possible, even for a resource the
inventory has never heard of (that is how drift gets cleaned up).
"""

from __future__ import annotations

from ipaddress import ip_address

from netops.application.ports import NetworkInventory
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.target import ChangeAction
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.firewall.rule import FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.policy import Violation

ADDRESS_TYPES = {DnsRecordType.A, DnsRecordType.AAAA}


class InventoryGuard:
    def __init__(self, inventory: NetworkInventory) -> None:
        self._inventory = inventory

    def violations(self, change_request: ChangeRequest) -> tuple[Violation, ...]:
        if change_request.action is not ChangeAction.CREATE:
            return ()
        match change_request.target:
            case DnsRecord() as record if record.type in ADDRESS_TYPES:
                return tuple(self._check_record(record))
            case LbBackend() as backend:
                return tuple(self._check_backend(backend))
            case DnsRecord() | FirewallRule():
                # A CNAME points to a name, not an address; firewall sources are often
                # outside the company (partners, SaaS): the inventory has nothing to say.
                return ()

    def record(self, change_request: ChangeRequest) -> None:
        """Tell the inventory about a completed change. Safe to run twice."""
        created = change_request.action is ChangeAction.CREATE
        note = f"{'Created' if created else 'Deleted'} by NetOps change request {change_request.id}"
        match change_request.target:
            case DnsRecord() as record if record.type in ADDRESS_TYPES:
                address = ip_address(record.value)
                if created:
                    self._inventory.assign_dns_name(address, record.fqdn, note=note)
                else:
                    self._inventory.release_dns_name(address, record.fqdn, note=note)
            case LbBackend() as backend:
                verb = "added to" if created else "removed from"
                self._inventory.annotate(
                    backend.address,
                    f"Backend port {backend.port.number} {verb} target group "
                    f"{backend.target_group} ({note})",
                )
            case DnsRecord() | FirewallRule():
                pass  # nothing the core NetBox models can hold (no CNAME, no firewall model)

    def _check_record(self, record: DnsRecord) -> list[Violation]:
        address = ip_address(record.value)
        found: list[Violation] = []
        if self._inventory.prefix_of(address) is None:
            found.append(Violation("INV-001", f"{address} is not in any prefix recorded in NetBox"))
        others = sorted(
            str(known.address)
            for known in self._inventory.addresses_named(record.fqdn)
            if known.address != address
        )
        if others:
            found.append(
                Violation(
                    "INV-002",
                    f"{record.fqdn} is already the name of {', '.join(others)} in NetBox",
                )
            )
        known = self._inventory.address(address)
        if known is not None and known.dns_name and known.dns_name != record.fqdn:
            found.append(
                Violation(
                    "INV-003",
                    f"{address} is already named {known.dns_name} in NetBox",
                )
            )
        return found

    def _check_backend(self, backend: LbBackend) -> list[Violation]:
        known = self._inventory.address(backend.address)
        if known is None or known.status != "active":
            state = "not recorded" if known is None else f"{known.status}, not active"
            return [
                Violation(
                    "INV-004",
                    f"backend {backend.address} is {state} in NetBox: "
                    "only known hosts can receive traffic",
                )
            ]
        return []
