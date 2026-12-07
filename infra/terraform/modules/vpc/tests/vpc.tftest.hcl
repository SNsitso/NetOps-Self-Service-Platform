mock_provider "aws" {}

variables {
  name_prefix        = "netops-test"
  cidr_block         = "10.20.0.0/16"
  availability_zones = ["us-east-1a", "us-east-1b"]
}

run "one_public_and_one_private_subnet_per_zone" {
  command = plan

  assert {
    condition     = length(aws_subnet.public) == 2 && length(aws_subnet.private) == 2
    error_message = "Two public and two private subnets expected."
  }

  assert {
    condition = (
      aws_subnet.public[0].cidr_block == "10.20.0.0/20" &&
      aws_subnet.public[1].cidr_block == "10.20.16.0/20" &&
      aws_subnet.private[0].cidr_block == "10.20.128.0/20" &&
      aws_subnet.private[1].cidr_block == "10.20.144.0/20"
    )
    error_message = "Subnet ranges are not the expected /20 blocks."
  }

  assert {
    condition     = alltrue([for s in aws_subnet.public : s.map_public_ip_on_launch == false])
    error_message = "Public addresses must never be assigned by default."
  }

  assert {
    condition     = aws_vpc.this.enable_dns_support && aws_vpc.this.enable_dns_hostnames
    error_message = "Private hosted zones need DNS support in the VPC."
  }
}

run "the_default_security_group_has_no_rules" {
  command = apply # its rules are computed by AWS: unknown until (simulated) apply

  assert {
    condition     = length(aws_default_security_group.this.ingress) == 0 && length(aws_default_security_group.this.egress) == 0
    error_message = "The default security group must stay empty."
  }
}

run "no_route_to_the_internet_from_private_subnets" {
  command = apply

  assert {
    condition     = length(aws_route_table.private.route) == 0
    error_message = "Private subnets must not route to the Internet."
  }
}

run "inputs_are_checked" {
  command = plan

  variables {
    name_prefix        = "NetOps"
    cidr_block         = "10.20.0.0/24"
    availability_zones = ["us-east-1a"]
  }

  expect_failures = [var.name_prefix, var.cidr_block, var.availability_zones]
}
