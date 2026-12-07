resource "terraform_data" "checks" {
  lifecycle {
    precondition {
      condition = (
        var.type == "A" ? can(regex("^(\\d{1,3}\\.){3}\\d{1,3}$", var.value)) && can(cidrhost("${var.value}/32", 0)) :
        var.type == "AAAA" ? strcontains(var.value, ":") && can(cidrhost("${var.value}/128", 0)) :
        can(regex("^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z]{2,63}$", var.value))
      )
      error_message = "value must be an IPv4 address for A, an IPv6 address for AAAA, a host name for CNAME."
    }
  }
}

resource "aws_route53_record" "this" {
  zone_id = var.zone_id
  name    = var.fqdn
  type    = var.type
  ttl     = var.ttl
  records = [var.value]

  # Never take over a record created outside the platform: the apply fails instead.
  allow_overwrite = false

  depends_on = [terraform_data.checks]
}
