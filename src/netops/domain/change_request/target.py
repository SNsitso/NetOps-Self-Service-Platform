"""What a change request does (action) and to what (target)."""

from enum import StrEnum

from netops.domain.dns.record import DnsRecord
from netops.domain.firewall.rule import FirewallRule
from netops.domain.load_balancer.backend import LbBackend


class ChangeAction(StrEnum):
    CREATE = "create"
    DELETE = "delete"


# Closed set of supported targets: adding a new kind of change means adding it here,
# and mypy then points at every place that must handle it.
type ChangeTarget = FirewallRule | DnsRecord | LbBackend
