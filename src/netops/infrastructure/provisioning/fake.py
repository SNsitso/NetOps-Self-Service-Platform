"""In-memory stand-in for Terraform, used until the real adapter exists and in demos.

It prints plans in Terraform's format, with the AWS resources the real modules will manage,
and keeps the "network" in memory so that verification and rollback behave sensibly.

Failures can be simulated for demos and tests by putting a marker in the justification:

- `[simulate:flaky-apply]`: the first two apply attempts fail with a transient error
- `[simulate:apply-failure]`: apply fails for good (provider refuses the change)
- `[simulate:verify-failure]`: the change is applied but verification fails
- `[simulate:rollback-failure]`: like verify-failure, and the rollback fails too
"""

from __future__ import annotations

import re
import threading
from collections import Counter

from netops.application.errors import ProvisioningError
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.dns.record import DnsRecord
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend


def _resource(target: ChangeTarget) -> tuple[str, str, dict[str, str]]:
    """(Terraform resource type, resource name, attributes) for a target."""
    match target:
        case FirewallRule():
            kind = (
                "aws_vpc_security_group_ingress_rule"
                if target.direction is Direction.INGRESS
                else "aws_vpc_security_group_egress_rule"
            )
            ports = target.ports
            attributes = {
                "security_group_id": f"data.aws_security_group.{target.security_group}.id",
                "ip_protocol": "-1" if target.protocol == "all" else str(target.protocol),
                "cidr_ipv4" if target.peer.version == 4 else "cidr_ipv6": str(target.peer),
            }
            if ports is not None:
                attributes["from_port"] = str(ports.first)
                attributes["to_port"] = str(ports.last)
            if target.description:
                attributes["description"] = target.description
        case DnsRecord():
            kind = "aws_route53_record"
            attributes = {
                "zone_id": f"data.aws_route53_zone.{target.zone}.zone_id",
                "name": target.fqdn,
                "type": str(target.type),
                "ttl": str(target.ttl),
                "records": f'["{target.value}"]',
            }
        case LbBackend():
            kind = "aws_lb_target_group_attachment"
            attributes = {
                "target_group_arn": f"data.aws_lb_target_group.{target.target_group}.arn",
                "target_id": str(target.address),
                "port": str(target.port),
            }
    name = re.sub(r"[^a-z0-9]+", "_", "_".join(str(p) for p in target.resource_key).lower())
    return kind, name.strip("_"), attributes


class FakeNetworkProvisioner:
    def __init__(self) -> None:
        self.resources: set[tuple[str, ...]] = set()
        self._lock = threading.Lock()  # activities run in a thread pool
        self._attempts: Counter[str] = Counter()

    def plan(self, change_request: ChangeRequest) -> str:
        kind, name, attributes = _resource(change_request.target)
        create = change_request.action is ChangeAction.CREATE
        sign, verb = ("+", "created") if create else ("-", "destroyed")
        width = max(len(key) for key in attributes)
        body = "\n".join(
            f"      {sign} {key.ljust(width)} = {_quote(value)}"
            for key, value in attributes.items()
        )
        counts = (
            "1 to add, 0 to change, 0 to destroy"
            if create
            else "0 to add, 0 to change, 1 to destroy"
        )
        return (
            "Terraform will perform the following actions:\n\n"
            f"  # {kind}.{name} will be {verb}\n"
            f'  {sign} resource "{kind}" "{name}" {{\n{body}\n    }}\n\n'
            f"Plan: {counts}."
        )

    def apply(self, change_request: ChangeRequest) -> None:
        if _simulates(change_request, "apply-failure"):
            raise ProvisioningError("InvalidPermission.Duplicate: the rule already exists")
        if _simulates(change_request, "flaky-apply"):
            with self._lock:
                self._attempts[str(change_request.id)] += 1
                attempt = self._attempts[str(change_request.id)]
            if attempt <= 2:
                raise ProvisioningError("RequestLimitExceeded: API throttled", transient=True)
        key = self._key(change_request)
        with self._lock:
            if change_request.action is ChangeAction.CREATE:
                self.resources.add(key)
            else:
                self.resources.discard(key)

    def verify(self, change_request: ChangeRequest) -> bool:
        if _simulates(change_request, "verify-failure") or _simulates(
            change_request, "rollback-failure"
        ):
            return False
        present = self._key(change_request) in self.resources
        return present if change_request.action is ChangeAction.CREATE else not present

    def rollback(self, change_request: ChangeRequest) -> None:
        if _simulates(change_request, "rollback-failure"):
            raise ProvisioningError("state lock held by another process")
        key = self._key(change_request)
        with self._lock:
            if change_request.action is ChangeAction.CREATE:
                self.resources.discard(key)
            else:
                self.resources.add(key)

    @staticmethod
    def _key(change_request: ChangeRequest) -> tuple[str, ...]:
        return (change_request.kind, *(str(p) for p in change_request.target.resource_key))


def _quote(value: str) -> str:
    return value if value.startswith(("[", "data.")) else f'"{value}"'


def _simulates(change_request: ChangeRequest, failure: str) -> bool:
    return f"[simulate:{failure}]" in change_request.justification
