"""Presentation helpers for the templates: labels, tones and summaries, no business rules."""

from __future__ import annotations

from datetime import datetime

from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.status import ChangeRequestStatus
from netops.domain.dns.record import DnsRecord
from netops.domain.firewall.rule import FirewallRule
from netops.domain.load_balancer.backend import LbBackend

S = ChangeRequestStatus

KIND_LABELS = {
    FirewallRule.KIND: "Firewall rule",
    DnsRecord.KIND: "DNS record",
    LbBackend.KIND: "Load balancer backend",
}

STAGE_LABELS = {
    "planning": "Planning the change",
    "awaiting_decision": "Waiting for an approver",
    "applying": "Applying the change",
    "verifying": "Verifying the change",
    "rolling_back": "Rolling back",
    "done": "Finished",
}

_TONES = {
    S.COMPLETED: "success",
    S.APPLYING: "running",
    S.VERIFYING: "running",
    S.ROLLING_BACK: "running",
    S.INVALID: "danger",
    S.REJECTED: "danger",
    S.EXPIRED: "danger",
    S.ROLLED_BACK: "danger",
    S.ROLLBACK_FAILED: "danger",
    S.CANCELLED: "neutral",
}


def status_tone(status: ChangeRequestStatus) -> str:
    return _TONES.get(status, "pending")


def status_label(status: ChangeRequestStatus) -> str:
    return status.value.replace("_", " ")


def describe(change_request: ChangeRequest) -> str:
    """One line a person recognises: what the change touches."""
    match change_request.target:
        case FirewallRule() as rule:
            ports = f"/{rule.ports}" if rule.ports else ""
            way = "from" if rule.direction == "ingress" else "to"
            return (
                f"{rule.security_group}: {rule.direction} {rule.protocol}{ports} {way} {rule.peer}"
            )
        case DnsRecord() as record:
            return f"{record.fqdn} {record.type} {record.value}"
        case LbBackend() as backend:
            return f"{backend.target_group}: {backend.address}:{backend.port.number}"


def plan_tone(line: str) -> str:
    """Colour a Terraform plan line like the terminal does."""
    stripped = line.lstrip()
    if stripped.startswith(("~", "-/+")):
        return "plan-change"
    if stripped.startswith("+"):
        return "plan-add"
    if stripped.startswith("-"):
        return "plan-remove"
    if stripped.startswith("#"):
        return "plan-comment"
    return ""


def when(moment: datetime | None) -> str:
    return f"{moment:%Y-%m-%d %H:%M} UTC" if moment else ""
