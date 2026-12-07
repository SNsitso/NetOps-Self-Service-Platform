# What the platform needs to carry out change requests (step 3.2 reads these outputs).

output "security_group_ids" {
  description = "Security group IDs by platform name."
  value       = module.security_groups.ids
}

output "dns_zone_id" {
  description = "Private hosted zone that receives DNS records."
  value       = module.dns_zone.zone_id
}

output "dns_zone_name" {
  description = "Name of the private zone."
  value       = module.dns_zone.name
}

output "target_group_arns" {
  description = "Target group ARNs by platform name."
  value       = module.alb.target_group_arns
}

output "alb_dns_name" {
  description = "Internal DNS name of the load balancer."
  value       = module.alb.dns_name
}
