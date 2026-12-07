mock_provider "aws" {}

variables {
  target_group_arn = "arn:aws:elasticloadbalancing:us-east-1:123456789012:targetgroup/billing-tg/0123456789abcdef"
  address          = "10.20.0.25"
  port             = 8080
}

run "registers_the_backend" {
  command = plan

  assert {
    condition = (
      aws_lb_target_group_attachment.this.target_id == "10.20.0.25" &&
      aws_lb_target_group_attachment.this.port == 8080
    )
    error_message = "Backend not registered as requested."
  }
}

run "malformed_inputs_are_refused" {
  command = plan

  variables {
    target_group_arn = "billing-tg"
    address          = "10.20.0.300"
    port             = 70000
  }

  expect_failures = [var.target_group_arn, var.address, var.port]
}
