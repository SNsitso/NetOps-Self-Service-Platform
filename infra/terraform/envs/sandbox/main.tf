# Foundation of the platform in a sandbox: the network that change requests modify.
# Cost while it exists: ALB about 16 USD/month + traffic, Route 53 zone 0.50 USD/month,
# VPC/subnets/security groups free, no NAT gateway. Destroy it after every session:
#   terraform -chdir=infra/terraform/envs/sandbox destroy

module "vpc" {
  source = "../../modules/vpc"

  name_prefix        = var.name_prefix
  cidr_block         = var.vpc_cidr
  availability_zones = var.availability_zones
}

module "security_groups" {
  source = "../../modules/security_groups"

  name_prefix = var.name_prefix
  vpc_id      = module.vpc.vpc_id
  groups      = var.security_groups
}

module "dns_zone" {
  source = "../../modules/dns_zone"

  zone_name     = var.internal_zone_name
  vpc_id        = module.vpc.vpc_id
  force_destroy = true # a sandbox is thrown away with its records
}

module "alb" {
  source = "../../modules/alb"

  name_prefix   = var.name_prefix
  vpc_id        = module.vpc.vpc_id
  vpc_cidr      = module.vpc.cidr_block
  subnet_ids    = module.vpc.private_subnet_ids
  allowed_cidrs = var.alb_allowed_cidrs
  target_groups = var.target_groups
}
