# One load balancer backend of a change request. Validations mirror the domain
# (netops.domain.load_balancer).

variable "target_group_arn" {
  description = "Target group that receives the backend (target type ip)."
  type        = string

  validation {
    condition     = can(regex("^arn:aws[a-z-]*:elasticloadbalancing:[a-z0-9-]+:\\d{12}:targetgroup/[A-Za-z0-9-]{1,32}/[0-9a-f]{16}$", var.target_group_arn))
    error_message = "target_group_arn must be the ARN of an ELBv2 target group."
  }
}

variable "address" {
  description = "Private IP address of the backend."
  type        = string

  validation {
    condition     = can(cidrhost("${var.address}/${strcontains(var.address, ":") ? 128 : 32}", 0))
    error_message = "address must be an IPv4 or IPv6 address."
  }
}

variable "port" {
  description = "Port the backend listens on."
  type        = number

  validation {
    condition     = var.port >= 1 && var.port <= 65535 && floor(var.port) == var.port
    error_message = "port must be an integer between 1 and 65535."
  }
}
