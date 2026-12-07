# One firewall rule of a change request. Validations mirror the domain (netops.domain.firewall):
# the platform already checked the request, the module refuses anything malformed anyway.

variable "security_group_id" {
  description = "Security group that receives the rule."
  type        = string

  validation {
    condition     = can(regex("^sg-[0-9a-f]{8,17}$", var.security_group_id))
    error_message = "security_group_id must look like sg-0123456789abcdef0."
  }
}

variable "direction" {
  description = "ingress (traffic coming in) or egress (traffic going out)."
  type        = string

  validation {
    condition     = contains(["ingress", "egress"], var.direction)
    error_message = "direction must be ingress or egress."
  }
}

variable "protocol" {
  description = "tcp, udp, icmp or all."
  type        = string

  validation {
    condition     = contains(["tcp", "udp", "icmp", "all"], var.protocol)
    error_message = "protocol must be tcp, udp, icmp or all."
  }
}

variable "from_port" {
  description = "First port (tcp and udp only)."
  type        = number
  default     = null
}

variable "to_port" {
  description = "Last port (tcp and udp only); equal to from_port for a single port."
  type        = number
  default     = null
}

variable "peer_cidr" {
  description = "Source (ingress) or destination (egress) network, IPv4 or IPv6."
  type        = string

  validation {
    condition     = can(cidrhost(var.peer_cidr, 0))
    error_message = "peer_cidr must be a CIDR, e.g. 10.20.0.0/16 or fd00::/64."
  }
}

variable "description" {
  description = "Shown in the AWS console; the platform puts the change request id in it."
  type        = string
  default     = ""

  validation {
    condition     = length(var.description) <= 255
    error_message = "description is limited to 255 characters."
  }
}

variable "tags" {
  description = "Extra tags for the rule."
  type        = map(string)
  default     = {}
}
