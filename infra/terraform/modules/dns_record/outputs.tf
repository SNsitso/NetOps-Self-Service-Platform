output "fqdn" {
  description = "Name of the record as Route 53 stores it."
  value       = aws_route53_record.this.fqdn
}
