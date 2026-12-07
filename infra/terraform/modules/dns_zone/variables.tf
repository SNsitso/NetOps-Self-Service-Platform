variable "zone_name" {
  description = "Private DNS zone, e.g. internal.example.com."
  type        = string

  validation {
    condition     = can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,63}$", var.zone_name))
    error_message = "zone_name must be a lowercase domain name without a trailing dot."
  }
}

variable "vpc_id" {
  description = "VPC that can resolve the zone."
  type        = string
}

variable "force_destroy" {
  description = "Delete the records left in the zone on destroy (true for throw-away sandboxes)."
  type        = bool
  default     = false
}

variable "tags" {
  description = "Extra tags for every resource."
  type        = map(string)
  default     = {}
}
