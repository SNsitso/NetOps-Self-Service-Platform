terraform {
  required_version = ">= 1.14"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # State: local for now. Step 3.2 moves it to S3 with locking (scripts/bootstrap-backend.sh).
}
