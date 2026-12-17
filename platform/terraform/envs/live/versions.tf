terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    # Live only (C15). Pinned exactly because the Iceberg table resource is a provider preview.
    snowflake = {
      source  = "snowflakedb/snowflake"
      version = "2.24.0"
    }
  }
}
