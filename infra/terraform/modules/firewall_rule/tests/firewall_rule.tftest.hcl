# Runs without AWS: the provider is simulated. `terraform test` in the module directory.
mock_provider "aws" {}

variables {
  security_group_id = "sg-0123456789abcdef0"
  direction         = "ingress"
  protocol          = "tcp"
  from_port         = 443
  to_port           = 443
  peer_cidr         = "10.20.0.0/16"
  description       = "change-request 7d0f6c1e"
}

run "ingress_tcp_port" {
  command = apply

  assert {
    condition     = length(aws_vpc_security_group_ingress_rule.this) == 1 && length(aws_vpc_security_group_egress_rule.this) == 0
    error_message = "An ingress rule, and only that, is expected."
  }

  assert {
    condition = (
      aws_vpc_security_group_ingress_rule.this[0].ip_protocol == "tcp" &&
      aws_vpc_security_group_ingress_rule.this[0].from_port == 443 &&
      aws_vpc_security_group_ingress_rule.this[0].cidr_ipv4 == "10.20.0.0/16" &&
      aws_vpc_security_group_ingress_rule.this[0].cidr_ipv6 == null
    )
    error_message = "Protocol, port or network not passed through."
  }

  assert {
    condition     = output.rule_id != null
    error_message = "The rule id must be exposed."
  }
}

run "egress_port_range_to_ipv6" {
  command = plan

  variables {
    direction = "egress"
    from_port = 8000
    to_port   = 8100
    peer_cidr = "fd00:1::/64"
  }

  assert {
    condition = (
      length(aws_vpc_security_group_egress_rule.this) == 1 &&
      aws_vpc_security_group_egress_rule.this[0].to_port == 8100 &&
      aws_vpc_security_group_egress_rule.this[0].cidr_ipv6 == "fd00:1::/64" &&
      aws_vpc_security_group_egress_rule.this[0].cidr_ipv4 == null
    )
    error_message = "IPv6 egress range not built as expected."
  }
}

run "icmp_takes_every_type" {
  command = plan

  variables {
    protocol  = "icmp"
    from_port = null
    to_port   = null
  }

  assert {
    condition     = aws_vpc_security_group_ingress_rule.this[0].from_port == -1 && aws_vpc_security_group_ingress_rule.this[0].to_port == -1
    error_message = "ICMP must use -1/-1."
  }
}

run "all_protocols_has_no_ports" {
  command = plan

  variables {
    direction = "egress"
    protocol  = "all"
    from_port = null
    to_port   = null
  }

  assert {
    condition     = aws_vpc_security_group_egress_rule.this[0].ip_protocol == "-1" && aws_vpc_security_group_egress_rule.this[0].from_port == null
    error_message = "all must become -1 without ports."
  }
}

run "tcp_needs_ports" {
  command = plan

  variables {
    from_port = null
    to_port   = null
  }

  expect_failures = [terraform_data.checks]
}

run "icmp_refuses_ports" {
  command = plan

  variables {
    protocol = "icmp"
  }

  expect_failures = [terraform_data.checks]
}

run "reversed_range_is_refused" {
  command = plan

  variables {
    from_port = 9000
    to_port   = 8000
  }

  expect_failures = [terraform_data.checks]
}

run "unknown_direction_is_refused" {
  command = plan

  variables {
    direction = "sideways"
  }

  expect_failures = [var.direction]
}

run "malformed_inputs_are_refused" {
  command = plan

  variables {
    security_group_id = "billing-frontend"
    protocol          = "gre"
    peer_cidr         = "10.20.0.1"
  }

  expect_failures = [var.security_group_id, var.protocol, var.peer_cidr]
}
