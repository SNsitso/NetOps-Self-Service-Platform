# Private hosted zone: only resolvable from inside the VPC. Records are added through the
# platform (modules/dns_record). Cost: about 0.50 USD per month and per zone.

resource "aws_route53_zone" "this" {
  name          = var.zone_name
  comment       = "Managed by the NetOps self-service platform"
  force_destroy = var.force_destroy

  vpc {
    vpc_id = var.vpc_id
  }

  tags = var.tags
}
