# One DNS record of a change request. Validations mirror the domain (netops.domain.dns).

variable "zone_id" {
  description = "Route 53 hosted zone that receives the record."
  type        = string

  validation {
    condition     = can(regex("^Z[0-9A-Z]{1,32}$", var.zone_id))
    error_message = "zone_id must be a Route 53 hosted zone ID, e.g. Z0123456789ABCDEFGHIJ."
  }
}

variable "fqdn" {
  description = "Full name of the record, e.g. billing.internal.example.com (the zone apex is allowed)."
  type        = string

  validation {
    condition     = can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,63}$", var.fqdn))
    error_message = "fqdn must be a lowercase domain name without a trailing dot."
  }
}

variable "type" {
  description = "A, AAAA or CNAME."
  type        = string

  validation {
    condition     = contains(["A", "AAAA", "CNAME"], var.type)
    error_message = "type must be A, AAAA or CNAME."
  }
}

variable "value" {
  description = "IPv4 address (A), IPv6 address (AAAA) or host name (CNAME)."
  type        = string
}

variable "ttl" {
  description = "Time to live in seconds."
  type        = number
  default     = 300

  validation {
    condition     = var.ttl >= 60 && var.ttl <= 86400
    error_message = "ttl must be between 60 and 86400 seconds."
  }
}
