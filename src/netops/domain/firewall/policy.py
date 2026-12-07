"""Firewall rules that a change request must respect (FW-xxx)."""

from __future__ import annotations

from dataclasses import dataclass

from netops.domain.change_request.target import ChangeAction
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.shared.network import Cidr, Protocol
from netops.domain.shared.policy import Violation

# Services that must never be reachable from a wide or public network.
DEFAULT_SENSITIVE_PORTS = frozenset(
    {
        22,  # SSH
        23,  # Telnet
        445,  # SMB
        1433,  # SQL Server
        2379,  # etcd
        3306,  # MySQL
        3389,  # RDP
        5432,  # PostgreSQL
        6379,  # Redis
        9200,  # Elasticsearch
        11211,  # Memcached
        27017,  # MongoDB
    }
)

DEFAULT_FORBIDDEN_CIDRS = (
    Cidr.parse("127.0.0.0/8"),  # loopback
    Cidr.parse("169.254.0.0/16"),  # link-local, includes the cloud metadata endpoint
    Cidr.parse("::1/128"),
    Cidr.parse("fe80::/10"),
)


@dataclass(frozen=True, slots=True)
class FirewallPolicy:
    forbidden_cidrs: tuple[Cidr, ...] = DEFAULT_FORBIDDEN_CIDRS
    world_open_tcp_ports: frozenset[int] = frozenset({80, 443})
    sensitive_ports: frozenset[int] = DEFAULT_SENSITIVE_PORTS
    min_sensitive_prefix_v4: int = 24
    min_sensitive_prefix_v6: int = 64
    max_port_range: int = 1024

    def check(self, rule: FirewallRule, action: ChangeAction) -> list[Violation]:
        if action is ChangeAction.DELETE:
            return []  # removing access is always allowed: that is how risky rules get cleaned up
        found: list[Violation] = []
        ingress = rule.direction is Direction.INGRESS

        if ingress and rule.is_world_open and not self._is_public_web(rule):
            allowed = ", ".join(str(p) for p in sorted(self.world_open_tcp_ports))
            found.append(
                Violation(
                    "FW-001",
                    f"ingress from {rule.peer} is only allowed for TCP ports {allowed}",
                )
            )
        # The whole internet overlaps everything; that case belongs to FW-001.
        if not rule.is_world_open and any(rule.peer.overlaps(n) for n in self.forbidden_cidrs):
            found.append(Violation("FW-002", f"{rule.peer} overlaps a forbidden network"))
        if ingress and (exposed := self._exposed_sensitive_ports(rule)):
            listed = ", ".join(str(p) for p in exposed)
            found.append(
                Violation(
                    "FW-003",
                    f"sensitive ports {listed} need a private source of at least "
                    f"/{self.min_sensitive_prefix_v4} (IPv4) or /{self.min_sensitive_prefix_v6} "
                    f"(IPv6), got {rule.peer}",
                )
            )
        if ingress and rule.protocol is Protocol.ALL:
            found.append(Violation("FW-004", "ingress rules must name a protocol, not 'all'"))
        if rule.ports is not None and rule.ports.size > self.max_port_range:
            found.append(
                Violation(
                    "FW-005",
                    f"port range {rule.ports} is wider than {self.max_port_range} ports",
                )
            )
        return found

    def _is_public_web(self, rule: FirewallRule) -> bool:
        if rule.protocol is not Protocol.TCP or rule.ports is None:
            return False
        first, last = rule.ports.first.number, rule.ports.last.number
        return all(p in self.world_open_tcp_ports for p in range(first, last + 1))

    def _exposed_sensitive_ports(self, rule: FirewallRule) -> list[int]:
        if rule.ports is None:
            return []
        hits = sorted(p for p in self.sensitive_ports if rule.ports.contains(p))
        min_prefix = (
            self.min_sensitive_prefix_v4 if rule.peer.version == 4 else self.min_sensitive_prefix_v6
        )
        narrow_and_private = rule.peer.is_private and rule.peer.prefix_length >= min_prefix
        return [] if narrow_and_private else hits
