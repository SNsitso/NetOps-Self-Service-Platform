locals {
  uses_ports = contains(["tcp", "udp"], var.protocol)
  is_ipv6    = strcontains(var.peer_cidr, ":")

  rule = {
    ip_protocol = var.protocol == "all" ? "-1" : var.protocol
    # ICMP: -1/-1 means every type and code. "all" takes no ports at all.
    from_port = local.uses_ports ? var.from_port : (var.protocol == "icmp" ? -1 : null)
    to_port   = local.uses_ports ? var.to_port : (var.protocol == "icmp" ? -1 : null)
    cidr_ipv4 = local.is_ipv6 ? null : var.peer_cidr
    cidr_ipv6 = local.is_ipv6 ? var.peer_cidr : null
  }
}

resource "terraform_data" "checks" {
  lifecycle {
    precondition {
      condition     = local.uses_ports == (var.from_port != null && var.to_port != null)
      error_message = "from_port and to_port are required for tcp and udp, and forbidden for icmp and all."
    }

    precondition {
      # Terraform evaluates both sides of || (no short-circuit): try() keeps null ports from
      # failing here; the first precondition reports them.
      condition = !local.uses_ports || try(
        var.from_port >= 1 && var.to_port <= 65535 && var.from_port <= var.to_port, false
      )
      error_message = "Ports must satisfy 1 <= from_port <= to_port <= 65535."
    }
  }
}

resource "aws_vpc_security_group_ingress_rule" "this" {
  count = var.direction == "ingress" ? 1 : 0

  security_group_id = var.security_group_id
  description       = var.description
  ip_protocol       = local.rule.ip_protocol
  from_port         = local.rule.from_port
  to_port           = local.rule.to_port
  cidr_ipv4         = local.rule.cidr_ipv4
  cidr_ipv6         = local.rule.cidr_ipv6
  tags              = var.tags

  depends_on = [terraform_data.checks]
}

resource "aws_vpc_security_group_egress_rule" "this" {
  count = var.direction == "egress" ? 1 : 0

  security_group_id = var.security_group_id
  description       = var.description
  ip_protocol       = local.rule.ip_protocol
  from_port         = local.rule.from_port
  to_port           = local.rule.to_port
  cidr_ipv4         = local.rule.cidr_ipv4
  cidr_ipv6         = local.rule.cidr_ipv6
  tags              = var.tags

  depends_on = [terraform_data.checks]
}
