output "rule_id" {
  description = "ID of the security group rule (sgr-...)."
  value       = one(concat(aws_vpc_security_group_ingress_rule.this[*].security_group_rule_id, aws_vpc_security_group_egress_rule.this[*].security_group_rule_id))
}
