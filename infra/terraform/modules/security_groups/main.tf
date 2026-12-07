# Empty security groups: their rules are not written here but requested through the platform,
# one change request at a time (modules/firewall_rule). This module only owns the groups.

resource "aws_security_group" "this" {
  for_each = var.groups

  name        = "${var.name_prefix}-${each.key}"
  description = each.value.description
  vpc_id      = var.vpc_id

  # Rules are separate resources (aws_vpc_security_group_*_rule): no inline rules here,
  # otherwise every apply of this module would delete the rules added by change requests.
  revoke_rules_on_delete = true

  tags = merge(var.tags, { Name = "${var.name_prefix}-${each.key}", "netops:security-group" = each.key })
}
