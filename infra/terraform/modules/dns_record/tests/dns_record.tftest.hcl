mock_provider "aws" {}

variables {
  zone_id = "Z0123456789ABCDEFGHIJ"
  fqdn    = "billing.internal.example.com"
  type    = "A"
  value   = "10.20.0.10"
}

run "a_record" {
  command = plan

  assert {
    condition = (
      aws_route53_record.this.name == "billing.internal.example.com" &&
      aws_route53_record.this.type == "A" &&
      aws_route53_record.this.ttl == 300 &&
      tolist(aws_route53_record.this.records) == tolist(["10.20.0.10"]) # a list literal is a tuple
    )
    error_message = "Record not built as requested."
  }

  assert {
    condition     = aws_route53_record.this.allow_overwrite == false
    error_message = "A record created outside the platform must never be taken over."
  }
}

run "aaaa_and_cname" {
  command = plan

  variables {
    type  = "AAAA"
    value = "fd00::10"
    ttl   = 3600
  }

  assert {
    condition     = aws_route53_record.this.ttl == 3600
    error_message = "TTL not passed through."
  }
}

run "cname" {
  command = plan

  variables {
    fqdn  = "www.internal.example.com"
    type  = "CNAME"
    value = "billing.internal.example.com"
  }

  assert {
    condition     = aws_route53_record.this.type == "CNAME"
    error_message = "CNAME expected."
  }
}

run "value_must_match_the_type" {
  command = plan

  variables {
    value = "billing.internal.example.com"
  }

  expect_failures = [terraform_data.checks]
}

run "ipv4_for_aaaa_is_refused" {
  command = plan

  variables {
    type = "AAAA"
  }

  expect_failures = [terraform_data.checks]
}

run "malformed_inputs_are_refused" {
  command = plan

  variables {
    zone_id = "internal.example.com"
    fqdn    = "Billing.Internal.Example.com."
    type    = "MX"
    ttl     = 5
  }

  expect_failures = [var.zone_id, var.fqdn, var.type, var.ttl]
}
