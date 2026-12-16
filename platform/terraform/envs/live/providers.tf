provider "aws" {
  region = var.region

  default_tags {
    tags = local.tags
  }
}

# The sign-in comes from SNOWFLAKE_* environment variables that the Terraform workflows set:
# the read-only plan user on pull requests, the apply user after the live environment's
# approval (C15). Only the one preview resource the snowflake module needs is turned on.
provider "snowflake" {
  preview_features_enabled = ["snowflake_iceberg_table_from_rest_resource"]
}
