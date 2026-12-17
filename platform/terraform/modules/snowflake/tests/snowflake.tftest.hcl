# Plan-only tests. No AWS or Snowflake calls are made.
# The real AWS provider runs so the policy documents build real JSON; the lookups that need an
# account are overridden. Snowflake is a mock provider.
# Run from the module folder: terraform init -backend=false, then terraform test.

provider "aws" {
  region                      = "us-east-1"
  access_key                  = "not-a-real-key"
  secret_key                  = "not-a-real-secret"
  skip_credentials_validation = true
  skip_requesting_account_id  = true
  skip_metadata_api_check     = true
}

mock_provider "snowflake" {}

override_data {
  target = data.aws_caller_identity.current
  values = {
    account_id = "123456789012"
  }
}

override_data {
  target = data.aws_partition.current
  values = {
    partition = "aws"
  }
}

override_data {
  target = data.aws_region.current
  values = {
    name = "us-east-1"
  }
}

variables {
  env                    = "live"
  lake_bucket_name       = "portfolio-live-lake-123456789012"
  glue_database_name     = "portfolio_live"
  lake_tables            = ["orbit_changed_satellite", "trail_point"]
  snowflake_iam_user_arn = "arn:aws:iam::999999999999:user/abc1-s"
  box_public_key         = "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAnotarealkeyAQAB"
}

# --- Places and compute ---------------------------------------------------------------------

run "database_and_schemas_use_the_oq21_names" {
  command = plan

  assert {
    condition     = snowflake_database.this.name == "SIGNAL_LIVE"
    error_message = "The database must be SIGNAL_<ENV>."
  }

  assert {
    condition     = snowflake_schema.lake.name == "LAKE" && snowflake_schema.lake.database == "SIGNAL_LIVE"
    error_message = "The lake tables go in SIGNAL_LIVE.LAKE."
  }

  assert {
    condition     = snowflake_schema.marts.name == "MARTS" && snowflake_schema.marts.database == "SIGNAL_LIVE"
    error_message = "The marts go in SIGNAL_LIVE.MARTS."
  }
}

run "warehouse_is_the_smallest_and_suspends_after_a_minute" {
  command = plan

  assert {
    condition     = snowflake_warehouse.this.name == "SIGNAL_WH" && upper(snowflake_warehouse.this.warehouse_size) == "XSMALL"
    error_message = "The warehouse must be SIGNAL_WH, X-Small."
  }

  assert {
    condition     = snowflake_warehouse.this.auto_suspend == 60 && snowflake_warehouse.this.statement_timeout_in_seconds == 300
    error_message = "The warehouse must suspend after 60 s and stop any query after 300 s."
  }

  assert {
    condition     = snowflake_warehouse.this.warehouse_type == "STANDARD" && snowflake_warehouse.this.generation == "2"
    error_message = "The warehouse must stay a standard Gen2 warehouse, as measured for OQ-4: left unset, the import would reset both to the account's defaults."
  }
}

# --- Reading the lake -----------------------------------------------------------------------

run "external_volume_reads_the_lake_and_never_writes" {
  command = plan

  assert {
    condition     = snowflake_external_volume.lake.allow_writes == "false"
    error_message = "Snowflake must never write to the lake."
  }

  assert {
    condition     = snowflake_external_volume.lake.storage_location[0].storage_base_url == "s3://portfolio-live-lake-123456789012/warehouse/"
    error_message = "The volume must point at the lake's warehouse/ folder."
  }

  assert {
    condition     = snowflake_external_volume.lake.storage_location[0].storage_aws_role_arn == "arn:aws:iam::123456789012:role/portfolio-live-snowflake-lake-read"
    error_message = "The volume must use this module's read-only role."
  }

  assert {
    condition     = snowflake_external_volume.lake.storage_location[0].storage_aws_external_id == "signal-live-lake-volume"
    error_message = "The volume must use its own external ID, which the role's trust names."
  }
}

run "catalog_integration_signs_glue_rest_calls_with_the_role" {
  command = plan

  assert {
    condition     = snowflake_catalog_integration_iceberg_rest.glue.rest_config[0].catalog_uri == "https://glue.us-east-1.amazonaws.com/iceberg"
    error_message = "The catalog must be Glue's Iceberg REST endpoint in the region."
  }

  assert {
    condition = (
      snowflake_catalog_integration_iceberg_rest.glue.rest_config[0].catalog_api_type == "AWS_GLUE"
      && snowflake_catalog_integration_iceberg_rest.glue.rest_config[0].catalog_name == "123456789012"
      && snowflake_catalog_integration_iceberg_rest.glue.catalog_namespace == "portfolio_live"
    )
    error_message = "The catalog must be this account's Glue catalog, namespace portfolio_<env>."
  }

  assert {
    condition = (
      snowflake_catalog_integration_iceberg_rest.glue.sigv4_rest_authentication[0].sigv4_iam_role == "arn:aws:iam::123456789012:role/portfolio-live-snowflake-lake-read"
      && snowflake_catalog_integration_iceberg_rest.glue.sigv4_rest_authentication[0].sigv4_signing_region == "us-east-1"
      && snowflake_catalog_integration_iceberg_rest.glue.sigv4_rest_authentication[0].sigv4_external_id == "signal-live-glue-catalog"
    )
    error_message = "Glue calls must be signed with the read-only role and the catalog's external ID."
  }
}

run "one_iceberg_table_per_lake_table_refreshed_only_by_the_nightly_run" {
  command = plan

  assert {
    condition     = length(snowflake_iceberg_table_from_rest.lake) == 2
    error_message = "Each listed Glue table must get one Iceberg table."
  }

  assert {
    condition = alltrue([for name, table in snowflake_iceberg_table_from_rest.lake :
      table.catalog_table_name == name && table.name == upper(name)
      && table.database == "SIGNAL_LIVE" && table.schema == "LAKE"
      && table.catalog_namespace == "portfolio_live"
      && table.auto_refresh == "false"
    ])
    error_message = "Each table must sit in LAKE, read its Glue table, and never refresh by itself."
  }
}

# --- The AWS role Snowflake uses ------------------------------------------------------------

run "role_trusts_only_snowflakes_user_with_the_two_external_ids" {
  command = plan

  assert {
    condition     = aws_iam_role.lake_read.name == "portfolio-live-snowflake-lake-read"
    error_message = "The role must be named portfolio-<env>-snowflake-lake-read."
  }

  assert {
    condition = (
      jsondecode(aws_iam_role.lake_read.assume_role_policy).Statement[0].Principal.AWS == "arn:aws:iam::999999999999:user/abc1-s"
      && toset(jsondecode(aws_iam_role.lake_read.assume_role_policy).Statement[0].Condition.StringEquals["sts:ExternalId"]) == toset(["signal-live-lake-volume", "signal-live-glue-catalog"])
    )
    error_message = "Only Snowflake's user, with one of the two external IDs, may assume the role."
  }
}

run "role_reads_only_the_listed_tables" {
  command = plan

  assert {
    condition = alltrue([for statement in jsondecode(aws_iam_role_policy.lake_read.policy).Statement :
      alltrue([for action in flatten([statement.Action]) : can(regex("^(glue:Get|s3:Get|s3:ListBucket$)", action))])
    ])
    error_message = "The role may only read: no write, delete or put action."
  }

  assert {
    condition = contains(
      flatten([for statement in jsondecode(aws_iam_role_policy.lake_read.policy).Statement : flatten([statement.Resource])]),
      "arn:aws:s3:::portfolio-live-lake-123456789012/warehouse/portfolio_live.db/trail_point/*"
    )
    error_message = "The role must read each listed table's files."
  }

  assert {
    condition = contains(
      flatten([for statement in jsondecode(aws_iam_role_policy.lake_read.policy).Statement : flatten([statement.Resource])]),
      "arn:aws:glue:us-east-1:123456789012:table/portfolio_live/orbit_changed_satellite"
    )
    error_message = "The role must read each listed table in Glue."
  }

  assert {
    condition = !anytrue([for resource in flatten([for statement in jsondecode(aws_iam_role_policy.lake_read.policy).Statement : flatten([statement.Resource])]) :
      endswith(resource, "/*") && !strcontains(resource, "/warehouse/portfolio_live.db/")
    ])
    error_message = "No file wildcard may reach outside the listed tables' folders."
  }
}

# --- Who may do what in Snowflake -----------------------------------------------------------

run "box_signs_in_as_a_service_user_with_a_key" {
  command = plan

  assert {
    condition = (
      snowflake_service_user.box.name == "SIGNAL_LIVE_BOX"
      && snowflake_service_user.box.rsa_public_key == "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAnotarealkeyAQAB"
      && snowflake_service_user.box.default_role == "SIGNAL_LIVE_REFRESH"
      && snowflake_service_user.box.default_warehouse == "SIGNAL_WH"
    )
    error_message = "The box must sign in as service user SIGNAL_<ENV>_BOX with its key, the refresh role and SIGNAL_WH."
  }

  assert {
    condition     = snowflake_grant_account_role.refresh_to_box.role_name == "SIGNAL_LIVE_REFRESH" && snowflake_grant_account_role.refresh_to_box.user_name == "SIGNAL_LIVE_BOX"
    error_message = "The box user must hold the refresh role."
  }

  assert {
    condition     = snowflake_grant_account_role.refresh_to_sysadmin.parent_role_name == "SYSADMIN"
    error_message = "The refresh role must sit under SYSADMIN, so Terraform can still change what it owns."
  }
}

run "refresh_role_owns_the_lake_tables_and_uses_only_what_it_needs" {
  command = plan

  assert {
    condition = alltrue([for name, grant in snowflake_grant_ownership.lake_table :
      grant.account_role_name == "SIGNAL_LIVE_REFRESH"
      && grant.on[0].object_type == "ICEBERG TABLE"
      && grant.on[0].object_name == "SIGNAL_LIVE.LAKE.${upper(name)}"
    ]) && length(snowflake_grant_ownership.lake_table) == 2
    error_message = "REFRESH needs ownership, so the refresh role must own each lake table, granted ON ICEBERG TABLE: SHOW GRANTS reports these tables as ICEBERG_TABLE, and the provider only finds a grant of the same type."
  }

  assert {
    condition = alltrue([for key, grant in snowflake_grant_privileges_to_account_role.refresh :
      grant.account_role_name == "SIGNAL_LIVE_REFRESH" && toset(grant.privileges) == toset(["USAGE"])
    ])
    error_message = "Beyond the tables, the refresh role gets USAGE only."
  }

  assert {
    condition = toset([for key, grant in snowflake_grant_privileges_to_account_role.refresh : key]) == toset(
      ["warehouse", "database", "lake_schema", "external_volume", "catalog_integration"]
    )
    error_message = "The refresh role must use the warehouse, database, LAKE, the volume and the catalog, and nothing in MARTS."
  }
}

run "plan_role_can_see_but_change_nothing" {
  command = plan

  assert {
    condition = alltrue([for key, grant in snowflake_grant_privileges_to_account_role.plan :
      grant.account_role_name == "SIGNAL_TERRAFORM_PLAN"
      && length(setsubtract(toset(grant.privileges), toset(["USAGE", "MONITOR", "REFERENCES"]))) == 0
    ])
    error_message = "The plan role may only see objects: USAGE, MONITOR or REFERENCES, never ownership or a write."
  }

  assert {
    condition     = toset(snowflake_grant_privileges_to_account_role.plan["warehouse"].privileges) == toset(["MONITOR", "USAGE"])
    error_message = "The plan role needs MONITOR and USAGE on the warehouse: the provider reads its settings with SHOW PARAMETERS IN WAREHOUSE, which needs USAGE."
  }
}

# --- Inputs ---------------------------------------------------------------------------------

run "rejects_an_unknown_environment" {
  command = plan

  variables {
    env = "staging"
  }

  expect_failures = [var.env]
}

run "rejects_a_key_with_its_header" {
  command = plan

  variables {
    box_public_key = "-----BEGIN PUBLIC KEY-----MIIBIjANBg-----END PUBLIC KEY-----"
  }

  expect_failures = [var.box_public_key]
}

run "rejects_an_empty_table_list" {
  command = plan

  variables {
    lake_tables = []
  }

  expect_failures = [var.lake_tables]
}
