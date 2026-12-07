output "zone_id" {
  description = "Route 53 hosted zone ID."
  value       = aws_route53_zone.this.zone_id
}

output "name" {
  description = "Zone name."
  value       = aws_route53_zone.this.name
}
