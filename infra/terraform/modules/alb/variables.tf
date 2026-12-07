variable "name_prefix" {
  description = "Prefix of every resource name (the ALB name is limited to 32 characters)."
  type        = string

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,20}$", var.name_prefix))
    error_message = "name_prefix: 2-21 lowercase letters, digits or hyphens (AWS limits ALB names)."
  }
}

variable "vpc_id" {
  description = "VPC of the load balancer and its targets."
  type        = string
}

variable "vpc_cidr" {
  description = "IPv4 range of the VPC: the load balancer only talks to targets inside it."
  type        = string
}

variable "subnet_ids" {
  description = "Subnets of the load balancer, in at least two availability zones."
  type        = list(string)

  validation {
    condition     = length(var.subnet_ids) >= 2
    error_message = "An application load balancer needs subnets in at least two availability zones."
  }
}

variable "internal" {
  description = "Internal load balancer (reachable from the private network only)."
  type        = bool
  default     = true
}

variable "allowed_cidrs" {
  description = "Networks allowed to reach the listener. Never 0.0.0.0/0 for an internal service."
  type        = list(string)

  validation {
    condition     = length(var.allowed_cidrs) > 0 && alltrue([for c in var.allowed_cidrs : can(cidrhost(c, 0))])
    error_message = "allowed_cidrs must be a non-empty list of IPv4 CIDRs."
  }
}

variable "certificate_arn" {
  description = "ACM certificate: if set, HTTPS on 443 and HTTP redirected to it. Null means HTTP only (sandbox)."
  type        = string
  default     = null
}

variable "target_groups" {
  description = "Target groups by name (the name used in change requests), with the path they serve."
  type = map(object({
    port              = number
    path_patterns     = list(string)
    health_check_path = optional(string, "/")
  }))

  validation {
    # Same rule as the domain (LbBackend.target_group), and the 32-character AWS limit.
    condition     = alltrue([for name in keys(var.target_groups) : can(regex("^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$", name))])
    error_message = "Target group names: 1-32 lowercase letters, digits or hyphens."
  }

  validation {
    condition     = alltrue([for tg in values(var.target_groups) : tg.port >= 1 && tg.port <= 65535])
    error_message = "Target group ports must be between 1 and 65535."
  }
}

variable "deletion_protection" {
  description = "Refuse to delete the load balancer (true in production, false in throw-away sandboxes)."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Extra tags for every resource."
  type        = map(string)
  default     = {}
}
