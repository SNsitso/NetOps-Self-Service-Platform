"""DNS rules that a change request must respect (DNS-xxx)."""

from __future__ import annotations

from dataclasses import dataclass, field

from netops.domain.change_request.target import ChangeAction
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.shared.policy import Violation


@dataclass(frozen=True, slots=True)
class DnsPolicy:
    # Zones the platform may change; empty means "any zone" (useful in development).
    managed_zones: frozenset[str] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        normalised = frozenset(z.strip().lower().removesuffix(".") for z in self.managed_zones)
        object.__setattr__(self, "managed_zones", normalised)

    def check(self, record: DnsRecord, action: ChangeAction) -> list[Violation]:
        found: list[Violation] = []
        if self.managed_zones and record.zone not in self.managed_zones:
            found.append(Violation("DNS-002", f"zone {record.zone} is not managed by the platform"))
        if action is ChangeAction.DELETE:
            return found
        if record.type is DnsRecordType.CNAME and record.is_apex:
            found.append(
                Violation(
                    "DNS-001",
                    f"a CNAME cannot be created at the zone apex {record.zone} (RFC 1912)",
                )
            )
        if record.type is DnsRecordType.CNAME and record.value == record.fqdn:
            found.append(Violation("DNS-003", f"{record.fqdn} cannot be a CNAME to itself"))
        return found
