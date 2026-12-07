"""HTTP schemas (Pydantic), the code side of docs/api/openapi.yaml.

They check the *shape* of the input; the domain value objects then check the business
meaning (a valid CIDR, a sensible TTL...) and the policy checks what is allowed.
"""

from __future__ import annotations

from datetime import datetime
from ipaddress import ip_address
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from netops.application.ports import Page
from netops.domain.change_request.change_request import ChangeRequest, StatusChange
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.errors import InvalidValueError
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.network import Cidr, Port, PortRange, Protocol
from netops.domain.shared.policy import Violation


class StrictModel(BaseModel):
    # Unknown fields are refused: no way to sneak in "requester" or "status" (mass assignment).
    model_config = ConfigDict(extra="forbid")


class FirewallRuleBody(StrictModel):
    kind: Literal["firewall_rule"]
    security_group: str = Field(pattern=r"^[a-z][a-z0-9-]{1,61}[a-z0-9]$")
    direction: Direction
    protocol: Protocol
    ports: str | None = Field(default=None, pattern=r"^[0-9]{1,5}(-[0-9]{1,5})?$")
    peer: str
    description: str = Field(default="", max_length=255)

    def to_domain(self) -> FirewallRule:
        return FirewallRule(
            security_group=self.security_group,
            direction=self.direction,
            protocol=self.protocol,
            ports=PortRange.parse(self.ports) if self.ports else None,
            peer=Cidr.parse(self.peer),
            description=self.description,
        )

    @classmethod
    def from_domain(cls, rule: FirewallRule) -> Self:
        return cls(
            kind="firewall_rule",
            security_group=rule.security_group,
            direction=rule.direction,
            protocol=rule.protocol,
            ports=str(rule.ports) if rule.ports else None,
            peer=str(rule.peer),
            description=rule.description,
        )


class DnsRecordBody(StrictModel):
    kind: Literal["dns_record"]
    zone: str
    name: str
    type: DnsRecordType
    value: str
    ttl: int = Field(default=300, ge=60, le=86400)

    def to_domain(self) -> DnsRecord:
        return DnsRecord(
            zone=self.zone, name=self.name, type=self.type, value=self.value, ttl=self.ttl
        )

    @classmethod
    def from_domain(cls, record: DnsRecord) -> Self:
        return cls(
            kind="dns_record",
            zone=record.zone,
            name=record.name,
            type=record.type,
            value=record.value,
            ttl=record.ttl,
        )


class LbBackendBody(StrictModel):
    kind: Literal["lb_backend"]
    target_group: str = Field(pattern=r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,30}[A-Za-z0-9])?$")
    address: str
    port: int = Field(ge=1, le=65535)

    def to_domain(self) -> LbBackend:
        try:
            address = ip_address(self.address.strip())
        except ValueError as exc:
            raise InvalidValueError(f"invalid backend address '{self.address}'") from exc
        return LbBackend(target_group=self.target_group, address=address, port=Port(self.port))

    @classmethod
    def from_domain(cls, backend: LbBackend) -> Self:
        return cls(
            kind="lb_backend",
            target_group=backend.target_group,
            address=str(backend.address),
            port=backend.port.number,
        )


TargetBody = Annotated[
    FirewallRuleBody | DnsRecordBody | LbBackendBody, Field(discriminator="kind")
]


def target_from_domain(target: ChangeTarget) -> FirewallRuleBody | DnsRecordBody | LbBackendBody:
    match target:
        case FirewallRule():
            return FirewallRuleBody.from_domain(target)
        case DnsRecord():
            return DnsRecordBody.from_domain(target)
        case LbBackend():
            return LbBackendBody.from_domain(target)


class ChangeRequestCreate(StrictModel):
    action: ChangeAction
    target: TargetBody
    justification: str = Field(min_length=10, max_length=1000)


class ApprovalDecision(StrictModel):
    comment: str | None = Field(default=None, max_length=1000)


class Reason(StrictModel):
    reason: str = Field(min_length=1, max_length=1000)


class ViolationOut(BaseModel):
    code: str
    message: str

    @classmethod
    def from_domain(cls, violation: Violation) -> Self:
        return cls(code=violation.code, message=violation.message)


class StatusChangeOut(BaseModel):
    from_status: ChangeRequestStatus | None
    to_status: ChangeRequestStatus
    at: datetime
    actor: str
    reason: str | None

    @classmethod
    def from_domain(cls, change: StatusChange) -> Self:
        return cls(
            from_status=change.from_status,
            to_status=change.to_status,
            at=change.at,
            actor=change.actor,
            reason=change.reason,
        )


class ChangeRequestOut(BaseModel):
    id: UUID
    kind: str
    action: ChangeAction
    target: TargetBody
    justification: str
    status: ChangeRequestStatus
    requester: str
    approver: str | None
    violations: list[ViolationOut]
    plan: str | None
    created_at: datetime
    updated_at: datetime
    history: list[StatusChangeOut]

    @classmethod
    def from_domain(cls, cr: ChangeRequest) -> Self:
        return cls(
            id=cr.id,
            kind=cr.kind,
            action=cr.action,
            target=target_from_domain(cr.target),
            justification=cr.justification,
            status=cr.status,
            requester=cr.requester,
            approver=cr.approver,
            violations=[ViolationOut.from_domain(v) for v in cr.violations],
            plan=cr.plan,
            created_at=cr.created_at,
            updated_at=cr.updated_at,
            history=[StatusChangeOut.from_domain(h) for h in cr.history],
        )


class WorkflowProgressOut(BaseModel):
    stage: Literal["planning", "awaiting_decision", "applying", "verifying", "rolling_back", "done"]
    approval_deadline: datetime | None


class ChangeRequestPage(BaseModel):
    items: list[ChangeRequestOut]
    total: int
    limit: int
    offset: int

    @classmethod
    def from_page(cls, page: Page, *, limit: int, offset: int) -> Self:
        return cls(
            items=[ChangeRequestOut.from_domain(cr) for cr in page.items],
            total=page.total,
            limit=limit,
            offset=offset,
        )


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class FieldError(BaseModel):
    field: str
    message: str


class Problem(BaseModel):
    """Problem Details for HTTP APIs (RFC 9457)."""

    type: str
    title: str
    status: int
    detail: str | None = None
    instance: str | None = None
    change_request_id: UUID | None = None
    violations: list[ViolationOut] | None = None
    errors: list[FieldError] | None = None
