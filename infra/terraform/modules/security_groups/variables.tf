variable "name_prefix" {
  description = "Prefix of the security group names."
  type        = string
}

variable "vpc_id" {
  description = "VPC the security groups belong to."
  type        = string
}

variable "groups" {
  description = "Security groups the platform manages, by name (the name used in change requests)."
  type = map(object({
    description = string
  }))

  validation {
    # Same rule as the domain (FirewallRule.security_group).
    condition     = alltrue([for name in keys(var.groups) : can(regex("^[a-z][a-z0-9-]{1,61}[a-z0-9]$", name))])
    error_message = "Security group names: 3-63 lowercase letters, digits or hyphens, starting with a letter."
  }
}

variable "tags" {
  description = "Extra tags for every resource."
  type        = map(string)
  default     = {}
}
