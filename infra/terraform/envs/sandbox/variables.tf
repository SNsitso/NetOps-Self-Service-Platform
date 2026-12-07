# Everything a sandbox may restrict is a variable: region, zones, names, sizes.
# Check the sandbox documentation for the allowed regions and services first.

variable "region" {
  description = "AWS region, e.g. us-east-1 (sandboxes often allow only one or two)."
  type        = string
}

variable "availability_zones" {
  description = "At least two zones of the region, e.g. [\"us-east-1a\", \"us-east-1b\"]."
  type        = list(string)
}

variable "environment" {
  description = "Environment name, used in tags."
  type        = string
  default     = "sandbox"
}

variable "name_prefix" {
  description = "Prefix of every resource name."
  type        = string
  default     = "netops-sbx"
}

variable "vpc_cidr" {
  description = "IPv4 range of the VPC."
  type        = string
  default     = "10.20.0.0/16"
}

variable "internal_zone_name" {
  description = "Private DNS zone managed by the platform."
  type        = string
  default     = "internal.example.com"
}

variable "security_groups" {
  description = "Security groups the platform manages (their rules come from change requests)."
  type        = map(object({ description = string }))
  default = {
    billing-frontend = { description = "Billing web frontend" }
    billing-api      = { description = "Billing API" }
    billing-db       = { description = "Billing database" }
  }
}

variable "target_groups" {
  description = "Target groups of the load balancer (their backends come from change requests)."
  type = map(object({
    port              = number
    path_patterns     = list(string)
    health_check_path = optional(string, "/")
  }))
  default = {
    billing-tg = { port = 8080, path_patterns = ["/billing/*"], health_check_path = "/health" }
  }
}

variable "alb_allowed_cidrs" {
  description = "Networks allowed to reach the internal load balancer."
  type        = list(string)
  default     = ["10.0.0.0/8"]
}
