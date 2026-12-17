terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    # Pinned exactly: the Iceberg table resource is a preview feature of the provider, and a
    # preview can change between releases (ADR 0015, C15 part 2).
    snowflake = {
      source  = "snowflakedb/snowflake"
      version = "2.24.0"
    }
  }
}
