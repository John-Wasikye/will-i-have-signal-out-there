variable "env" {
  description = "Environment name. Only live has Snowflake; dev stays on DuckDB."
  type        = string

  validation {
    condition     = contains(["dev", "live"], var.env)
    error_message = "The env variable must be either \"dev\" or \"live\"."
  }
}

variable "lake_bucket_name" {
  description = "The lake bucket. Its warehouse/ folder holds the Iceberg tables."
  type        = string
}

variable "glue_database_name" {
  description = "The Glue database that lists the Iceberg tables, for example portfolio_live."
  type        = string
}

variable "lake_tables" {
  description = "Glue table names that Snowflake reads. Each gets a read-only Iceberg table in LAKE."
  type        = list(string)

  validation {
    condition     = length(var.lake_tables) > 0 && alltrue([for name in var.lake_tables : can(regex("^[a-z][a-z0-9_]*$", name))])
    error_message = "Give at least one table, each a lower-case Glue table name."
  }
}

variable "snowflake_iam_user_arn" {
  description = "The AWS IAM user Snowflake signs in as for this account (DESC EXTERNAL VOLUME shows it)."
  type        = string

  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:user/[A-Za-z0-9+=,.@_-]+$", var.snowflake_iam_user_arn))
    error_message = "The snowflake_iam_user_arn must be an IAM user ARN."
  }
}

variable "box_public_key" {
  description = "RSA public key of the box's Snowflake user, on one line without its header and footer. Its private key is in Parameter Store."
  type        = string

  validation {
    condition     = can(regex("^MII[A-Za-z0-9+/=]+$", var.box_public_key))
    error_message = "The box_public_key must be a base64 RSA public key on one line, without BEGIN or END lines."
  }
}

variable "terraform_plan_role" {
  description = "Snowflake account role of the read-only user that Terraform plans sign in as (created by platform/snowflake/bootstrap.sql)."
  type        = string
  default     = "SIGNAL_TERRAFORM_PLAN"
}
