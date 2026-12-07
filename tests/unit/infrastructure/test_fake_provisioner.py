"""The in-memory network used until Terraform is wired."""

from uuid import uuid4

import pytest

from netops.domain.change_request.change_request import ChangeRequest
from netops.domain.change_request.target import ChangeAction, ChangeTarget
from netops.domain.dns.record import DnsRecord, DnsRecordType
from netops.domain.firewall.rule import Direction, FirewallRule
from netops.domain.load_balancer.backend import LbBackend
from netops.domain.shared.network import Cidr, PortRange, Protocol
from netops.infrastructure.provisioning.fake import FakeNetworkProvisioner
from tests.fakes import T0

RULE = FirewallRule(
    security_group="payments-api",
    direction=Direction.INGRESS,
    protocol=Protocol.TCP,
    ports=PortRange.parse("8000-8080"),
    peer=Cidr.parse("10.20.0.0/16"),
    description="billing",
)


def request(target: ChangeTarget, action: ChangeAction = ChangeAction.CREATE) -> ChangeRequest:
    return ChangeRequest.submit(
        id=uuid4(),
        requester="alice",
        action=action,
        target=target,
        justification="Provisioner test",
        at=T0,
    )


@pytest.mark.parametrize(
    ("target", "resource"),
    [
        (RULE, 'resource "aws_vpc_security_group_ingress_rule"'),
        (
            FirewallRule(
                security_group="payments-api",
                direction=Direction.EGRESS,
                protocol=Protocol.ALL,
                ports=None,
                peer=Cidr.parse("2001:db8::/32"),
            ),
            'resource "aws_vpc_security_group_egress_rule"',
        ),
        (
            DnsRecord(
                zone="example.com", name="www", type=DnsRecordType.CNAME, value="lb.example.com"
            ),
            'resource "aws_route53_record"',
        ),
        (LbBackend.of("billing-tg", "10.0.0.5", 80), 'resource "aws_lb_target_group_attachment"'),
    ],
)
def test_plans_look_like_terraform(target: ChangeTarget, resource: str) -> None:
    plan = FakeNetworkProvisioner().plan(request(target))

    assert plan.startswith("Terraform will perform the following actions:")
    assert resource in plan
    assert plan.endswith("Plan: 1 to add, 0 to change, 0 to destroy.")


def test_a_firewall_plan_shows_ports_and_network() -> None:
    plan = FakeNetworkProvisioner().plan(request(RULE))

    assert '+ from_port         = "8000"' in plan
    assert '+ cidr_ipv4         = "10.20.0.0/16"' in plan
    assert "will be created" in plan


def test_a_delete_plan_destroys() -> None:
    plan = FakeNetworkProvisioner().plan(request(RULE, ChangeAction.DELETE))

    assert "will be destroyed" in plan
    assert "Plan: 0 to add, 0 to change, 1 to destroy." in plan


def test_apply_verify_and_rollback_a_creation() -> None:
    network, cr = FakeNetworkProvisioner(), request(RULE)

    assert network.verify(cr) is False
    network.apply(cr)
    assert network.verify(cr) is True
    network.rollback(cr)
    assert network.resources == set()


def test_apply_verify_and_rollback_a_deletion() -> None:
    network = FakeNetworkProvisioner()
    network.apply(request(RULE))
    delete = request(RULE, ChangeAction.DELETE)

    network.apply(delete)
    assert network.verify(delete) is True
    network.rollback(delete)
    assert len(network.resources) == 1
