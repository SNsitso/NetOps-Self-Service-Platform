# What the platform needs to carry out change requests: the change workspaces read these
# outputs through terraform_remote_state, by the names used in change requests.

output "security_group_ids" {
  description = "Security group IDs by platform name."
  value       = module.security_groups.ids
}

output "dns_zone_ids" {
  description = "Private hosted zone IDs by zone name (change requests name the zone)."
  value       = { (module.dns_zone.name) = module.dns_zone.zone_id }
}

output "target_group_arns" {
  description = "Target group ARNs by platform name."
  value       = module.alb.target_group_arns
}

output "alb_dns_name" {
  description = "Internal DNS name of the load balancer."
  value       = module.alb.dns_name
}
