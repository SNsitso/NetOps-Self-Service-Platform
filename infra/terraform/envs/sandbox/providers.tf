# Credentials only come from the environment (AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY,
# AWS_SESSION_TOKEN or AWS_PROFILE): never in this repository.
provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project     = "netops-self-service"
      Environment = var.environment
      ManagedBy   = "terraform"
    }
  }
}
