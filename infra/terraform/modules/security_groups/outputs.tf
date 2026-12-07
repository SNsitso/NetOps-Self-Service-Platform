output "ids" {
  description = "Security group IDs by platform name."
  value       = { for name, group in aws_security_group.this : name => group.id }
}
