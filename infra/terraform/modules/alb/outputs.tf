output "dns_name" {
  description = "DNS name of the load balancer."
  value       = aws_lb.this.dns_name
}

output "zone_id" {
  description = "Hosted zone of the load balancer, for Route 53 alias records."
  value       = aws_lb.this.zone_id
}

output "security_group_id" {
  description = "Security group of the load balancer (allow it on the backends)."
  value       = aws_security_group.alb.id
}

output "target_group_arns" {
  description = "Target group ARNs by platform name."
  value       = { for name, tg in aws_lb_target_group.this : name => tg.arn }
}
