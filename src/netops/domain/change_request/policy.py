"""Change policy: every rule a change request must pass before it is planned.

Each bounded context owns its rules (FirewallPolicy, DnsPolicy, LbPolicy); this domain
service dispatches to the right one and adds the rules that span requests (conflicts).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.dns.policy import DnsPolicy
from netops.domain.dns.record import DnsRecord
from netops.domain.firewall.policy import FirewallPolicy
from netops.domain.firewall.rule import FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.load_balancer.policy import LbPolicy
from netops.domain.shared.policy import Violation


@dataclass(frozen=True, slots=True)
class ChangePolicy:
    firewall: FirewallPolicy = field(default_factory=FirewallPolicy)
    dns: DnsPolicy = field(default_factory=DnsPolicy)
    load_balancer: LbPolicy = field(default_factory=LbPolicy)

    def evaluate(
        self, request: ChangeRequest, *, pending: Iterable[ChangeRequest]
    ) -> tuple[Violation, ...]:
        """Every violation of `request`; `pending` are the other requests still in progress."""
        found: list[Violation] = []
        match request.target:
            case FirewallRule() as rule:
                found += self.firewall.check(rule, request.action)
            case DnsRecord() as record:
                found += self.dns.check(record, request.action)
            case LbBackend() as backend:
                found += self.load_balancer.check(backend, request.action)
        found += _conflicts(request, pending)
        return tuple(found)

    def screen(
        self, request: ChangeRequest, *, pending: Iterable[ChangeRequest], at: datetime
    ) -> None:
        """Evaluate `request` and move it to VALIDATED or INVALID."""
        violations = self.evaluate(request, pending=pending)
        if violations:
            request.invalidate(violations, at=at)
        else:
            request.validate(at=at)


def _conflicts(request: ChangeRequest, pending: Iterable[ChangeRequest]) -> list[Violation]:
    """CHG-001: two live requests on the same resource would race each other at apply time."""
    return [
        Violation(
            "CHG-001",
            f"change request {other.id} on the same {request.kind} is still {other.status}",
        )
        for other in pending
        if other.id != request.id
        and not other.status.is_terminal
        and other.kind == request.kind
        and other.target.resource_key == request.target.resource_key
    ]
