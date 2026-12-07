"""Explicit translation between domain objects and database rows (ADR-0001)."""

from __future__ import annotations

from ipaddress import ip_address
from typing import Any

from netops.domain.change_request.change_request import ChangeRequest, StatusChange
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.network import Cidr, Port, PortRange, Protocol
from netops.domain.shared.policy import Violation
from netops.infrastructure.db.models import ChangeRequestRow, StatusChangeRow


def target_to_json(target: ChangeTarget) -> dict[str, Any]:
    match target:
        case FirewallRule():
            return {
                "kind": target.KIND,
                "security_group": target.security_group,
                "direction": target.direction.value,
                "protocol": target.protocol.value,
                "ports": str(target.ports) if target.ports else None,
                "peer": str(target.peer),
                "description": target.description,
            }
        case DnsRecord():
            return {
                "kind": target.KIND,
                "zone": target.zone,
                "name": target.name,
                "type": target.type.value,
                "value": target.value,
                "ttl": target.ttl,
            }
        case LbBackend():
            return {
                "kind": target.KIND,
                "target_group": target.target_group,
                "address": str(target.address),
                "port": target.port.number,
            }


def target_from_json(data: dict[str, Any]) -> ChangeTarget:
    match data["kind"]:
        case FirewallRule.KIND:
            return FirewallRule(
                security_group=data["security_group"],
                direction=Direction(data["direction"]),
                protocol=Protocol(data["protocol"]),
                ports=PortRange.parse(data["ports"]) if data["ports"] else None,
                peer=Cidr.parse(data["peer"]),
                description=data["description"],
            )
        case DnsRecord.KIND:
            return DnsRecord(
                zone=data["zone"],
                name=data["name"],
                type=DnsRecordType(data["type"]),
                value=data["value"],
                ttl=data["ttl"],
            )
        case LbBackend.KIND:
            return LbBackend(
                target_group=data["target_group"],
                address=ip_address(data["address"]),
                port=Port(data["port"]),
            )
        case other:
            raise ValueError(f"unknown target kind in database: {other!r}")


def resource_key_to_text(target: ChangeTarget) -> str:
    return "|".join(str(part) for part in target.resource_key)


def _history_row(position: int, change: StatusChange) -> StatusChangeRow:
    return StatusChangeRow(
        position=position,
        from_status=change.from_status.value if change.from_status else None,
        to_status=change.to_status.value,
        at=change.at,
        actor=change.actor,
        reason=change.reason,
    )


def to_row(change_request: ChangeRequest) -> ChangeRequestRow:
    row = ChangeRequestRow(
        id=change_request.id,
        kind=change_request.kind,
        action=change_request.action.value,
        target=target_to_json(change_request.target),
        resource_key=resource_key_to_text(change_request.target),
        justification=change_request.justification,
        requester=change_request.requester,
        created_at=change_request.created_at,
        history=[],
    )
    update_row(row, change_request)
    return row


def update_row(row: ChangeRequestRow, change_request: ChangeRequest) -> None:
    """Copy the mutable state; history is append-only, so only new entries are added."""
    row.status = change_request.status.value
    row.approver = change_request.approver
    row.violations = [{"code": v.code, "message": v.message} for v in change_request.violations]
    row.updated_at = change_request.updated_at
    row.plan = change_request.plan
    known = len(row.history)
    for position, change in enumerate(change_request.history[known:], start=known):
        row.history.append(_history_row(position, change))


def to_domain(row: ChangeRequestRow) -> ChangeRequest:
    return ChangeRequest(
        id=row.id,
        requester=row.requester,
        action=ChangeAction(row.action),
        target=target_from_json(row.target),
        justification=row.justification,
        status=ChangeRequestStatus(row.status),
        created_at=row.created_at,
        updated_at=row.updated_at,
        approver=row.approver,
        violations=[Violation(v["code"], v["message"]) for v in row.violations],
        plan=row.plan,
        history=[
            StatusChange(
                ChangeRequestStatus(h.from_status) if h.from_status else None,
                ChangeRequestStatus(h.to_status),
                h.at,
                h.actor,
                h.reason,
            )
            for h in row.history
        ],
    )
