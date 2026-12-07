mock_provider "aws" {}

variables {
  name_prefix = "netops-test"
  vpc_id      = "vpc-0123456789abcdef0"
  groups = {
    billing-frontend = { description = "Billing web frontend" }
    billing-api      = { description = "Billing API" }
  }
}

run "one_empty_group_per_entry" {
  command = apply

  assert {
    condition     = length(aws_security_group.this) == 2
    error_message = "One security group per entry expected."
  }

  assert {
    condition     = aws_security_group.this["billing-api"].name == "netops-test-billing-api"
    error_message = "Names must be prefixed."
  }

  assert {
    condition     = alltrue([for g in aws_security_group.this : length(g.ingress) == 0 && length(g.egress) == 0])
    error_message = "Rules belong to change requests, never inline."
  }

  assert {
    condition     = keys(output.ids) == ["billing-api", "billing-frontend"]
    error_message = "IDs must be exposed by platform name."
  }
}

run "names_follow_the_domain_rule" {
  command = plan

  variables {
    groups = { "Billing_Frontend" = { description = "Bad name" } }
  }

  expect_failures = [var.groups]
}
