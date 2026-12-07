"""Presentation helpers of the portal."""

from uuid import uuid4

import pytest

from netops.api.portal.views import describe, plan_tone, status_label, status_tone, when
from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.status import ChangeRequestStatus as S
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.network import Cidr, Protocol
from tests.fakes import T0


def change(target: ChangeTarget) -> ChangeRequest:
    return ChangeRequest.submit(
        id=uuid4(),
        requester="alice",
        action=ChangeAction.CREATE,
        target=target,
        justification="A change for the presentation tests",
        at=T0,
    )


@pytest.mark.parametrize(
    ("target", "summary"),
    [
        (
            FirewallRule(
                security_group="billing-db",
                direction=Direction.EGRESS,
                protocol=Protocol.ICMP,
                ports=None,
                peer=Cidr.parse("10.0.0.0/8"),
            ),
            "billing-db: egress icmp to 10.0.0.0/8",
        ),
        (
            DnsRecord(
                zone="internal.example.com", name="billing", type=DnsRecordType.A, value="10.0.0.9"
            ),
            "billing.internal.example.com A 10.0.0.9",
        ),
        (LbBackend.of("billing-tg", "10.0.0.5", 8080), "billing-tg: 10.0.0.5:8080"),
    ],
)
def test_describe(target: ChangeTarget, summary: str) -> None:
    assert describe(change(target)) == summary


@pytest.mark.parametrize(
    ("line", "tone"),
    [
        ('  + resource "aws_route53_record" "x" {', "plan-add"),
        ("  - ttl = 300", "plan-remove"),
        ("  ~ ttl = 300 -> 600", "plan-change"),
        ("-/+ resource must be replaced", "plan-change"),
        ("  # aws_route53_record.x will be created", "plan-comment"),
        ("Plan: 1 to add, 0 to change, 0 to destroy.", ""),
    ],
)
def test_plan_lines_are_coloured_like_terraform(line: str, tone: str) -> None:
    assert plan_tone(line) == tone


def test_status_presentation() -> None:
    assert status_label(S.ROLLBACK_FAILED) == "rollback failed"
    assert status_tone(S.COMPLETED) == "success"
    assert status_tone(S.APPLYING) == "running"
    assert status_tone(S.PLANNED) == "pending"
    assert status_tone(S.CANCELLED) == "neutral"
    assert status_tone(S.ROLLED_BACK) == "danger"


def test_when() -> None:
    assert when(T0) == "2026-12-07 09:00 UTC"
    assert when(None) == ""


def test_vendored_htmx_is_the_published_file() -> None:
    # dist/htmx.min.js of htmx.org@2.0.4 on npm (tarball integrity checked when vendoring).
    import hashlib
    from pathlib import Path

    import netops.api.portal

    path = Path(netops.api.portal.__file__).parent / "static" / "htmx-2.0.4.min.js"
    assert (
        hashlib.sha256(path.read_bytes()).hexdigest()
        == "e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447"
    )
