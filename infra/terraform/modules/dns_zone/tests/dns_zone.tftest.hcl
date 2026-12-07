mock_provider "aws" {}

variables {
  zone_name = "internal.example.com"
  vpc_id    = "vpc-0123456789abcdef0"
}

run "private_zone_attached_to_the_vpc" {
  command = plan

  assert {
    condition     = aws_route53_zone.this.name == "internal.example.com" && length(aws_route53_zone.this.vpc) == 1
    error_message = "A private zone attached to the VPC is expected."
  }

  assert {
    condition     = aws_route53_zone.this.force_destroy == false
    error_message = "Records must be protected by default."
  }
}

run "zone_name_is_checked" {
  command = plan

  variables {
    zone_name = "Internal.Example.com."
  }

  expect_failures = [var.zone_name]
}
