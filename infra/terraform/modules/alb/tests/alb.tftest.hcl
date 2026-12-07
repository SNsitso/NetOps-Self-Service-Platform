mock_provider "aws" {
  # ARNs are checked by the provider: give the simulated resources realistic ones.
  mock_resource "aws_lb" {
    defaults = {
      arn = "arn:aws:elasticloadbalancing:us-east-1:123456789012:loadbalancer/app/netops-test-alb/0123456789abcdef"
    }
  }
  mock_resource "aws_lb_listener" {
    defaults = {
      arn = "arn:aws:elasticloadbalancing:us-east-1:123456789012:listener/app/netops-test-alb/0123456789abcdef/0123456789abcdef"
    }
  }
  mock_resource "aws_lb_target_group" {
    defaults = {
      arn = "arn:aws:elasticloadbalancing:us-east-1:123456789012:targetgroup/billing-tg/0123456789abcdef"
    }
  }
}

variables {
  name_prefix   = "netops-test"
  vpc_id        = "vpc-0123456789abcdef0"
  vpc_cidr      = "10.20.0.0/16"
  subnet_ids    = ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"]
  allowed_cidrs = ["10.0.0.0/8"]
  target_groups = {
    billing-tg = { port = 8080, path_patterns = ["/billing/*"], health_check_path = "/health" }
    reports-tg = { port = 9000, path_patterns = ["/reports/*"] }
  }
}

run "internal_http_load_balancer" {
  command = apply

  assert {
    condition     = aws_lb.this.internal && aws_lb.this.drop_invalid_header_fields
    error_message = "Internal, and malformed headers dropped."
  }

  assert {
    condition     = length(aws_lb_listener.https) == 0 && aws_lb_listener.http.default_action[0].type == "fixed-response"
    error_message = "Without certificate: HTTP only, unknown paths answer 404."
  }

  assert {
    condition     = keys(aws_vpc_security_group_ingress_rule.listener) == ["10.0.0.0/8-80"]
    error_message = "Only the allowed networks reach the listener."
  }

  assert {
    condition     = aws_vpc_security_group_egress_rule.targets.cidr_ipv4 == "10.20.0.0/16"
    error_message = "The load balancer only talks to the VPC."
  }

  assert {
    condition = (
      aws_lb_target_group.this["billing-tg"].target_type == "ip" &&
      aws_lb_target_group.this["billing-tg"].health_check[0].path == "/health" &&
      aws_lb_target_group.this["reports-tg"].health_check[0].path == "/"
    )
    error_message = "IP target groups with their health checks expected."
  }

  assert {
    condition     = aws_lb_listener_rule.route["billing-tg"].priority == 100 && aws_lb_listener_rule.route["reports-tg"].priority == 110
    error_message = "Rule priorities must be stable."
  }

  assert {
    condition     = length(output.target_group_arns) == 2
    error_message = "Target group ARNs must be exposed by name."
  }
}

run "https_when_a_certificate_is_given" {
  command = apply

  variables {
    certificate_arn = "arn:aws:acm:us-east-1:123456789012:certificate/0123abcd-0123-4567-89ab-0123456789ab"
  }

  assert {
    condition     = length(aws_lb_listener.https) == 1 && aws_lb_listener.http.default_action[0].type == "redirect"
    error_message = "HTTPS listener, and HTTP redirected to it."
  }

  assert {
    condition     = length(aws_vpc_security_group_ingress_rule.listener) == 2
    error_message = "Ports 80 and 443 open to the allowed networks."
  }
}

run "inputs_are_checked" {
  command = plan

  variables {
    name_prefix   = "a-very-long-name-prefix-for-alb"
    subnet_ids    = ["subnet-0123456789abcdef0"]
    allowed_cidrs = []
    target_groups = { "Billing_TG" = { port = 0, path_patterns = ["/"] } }
  }

  expect_failures = [var.name_prefix, var.subnet_ids, var.allowed_cidrs, var.target_groups]
}
