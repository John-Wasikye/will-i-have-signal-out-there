# Snowflake reads the lake's Iceberg tables through Glue (C15, ADR 0015, OQ-4).
#
# Snowflake signs in to AWS as its own IAM user and assumes one read-only role, once for the
# Glue Iceberg REST catalog and once for the files. Each use has its own external ID, set here so
# the role's trust is known before Snowflake creates anything. Auto-refresh stays off: the nightly
# run's refresh_snowflake step decides when Snowflake moves forward.
#
# The account-wide guards (the 3-credit resource monitor and the statement timeout) need
# ACCOUNTADMIN, so platform/snowflake/bootstrap.sql sets them, not Terraform.

data "aws_partition" "current" {}

data "aws_caller_identity" "current" {}

data "aws_region" "current" {}

locals {
  env_upper = upper(var.env)
  database  = "SIGNAL_${local.env_upper}"

  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.name

  role_name = "portfolio-${var.env}-snowflake-lake-read"
  # Built from its name, so the volume and the catalog know it before the role exists.
  role_arn = "arn:${local.partition}:iam::${local.account_id}:role/${local.role_name}"

  volume_external_id  = "signal-${var.env}-lake-volume"
  catalog_external_id = "signal-${var.env}-glue-catalog"

  bucket_arn   = "arn:${local.partition}:s3:::${var.lake_bucket_name}"
  table_prefix = "warehouse/${var.glue_database_name}.db"

  refresh_role = "SIGNAL_${local.env_upper}_REFRESH"
  box_user     = "SIGNAL_${local.env_upper}_BOX"
}

# --- The AWS role Snowflake assumes ---------------------------------------------------------

data "aws_iam_policy_document" "lake_read_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRole"]

    principals {
      type        = "AWS"
      identifiers = [var.snowflake_iam_user_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "sts:ExternalId"
      values   = [local.volume_external_id, local.catalog_external_id]
    }
  }
}

resource "aws_iam_role" "lake_read" {
  name               = local.role_name
  description        = "Snowflake reads the listed ${var.env} lake tables through Glue. Read only."
  assume_role_policy = data.aws_iam_policy_document.lake_read_trust.json
}

data "aws_iam_policy_document" "lake_read" {
  statement {
    sid     = "ReadListedTablesInGlue"
    effect  = "Allow"
    actions = ["glue:GetCatalog", "glue:GetDatabase", "glue:GetDatabases", "glue:GetTable", "glue:GetTables"]
    resources = concat(
      [
        "arn:${local.partition}:glue:${local.region}:${local.account_id}:catalog",
        "arn:${local.partition}:glue:${local.region}:${local.account_id}:database/${var.glue_database_name}",
      ],
      [for name in var.lake_tables : "arn:${local.partition}:glue:${local.region}:${local.account_id}:table/${var.glue_database_name}/${name}"],
    )
  }

  statement {
    sid       = "ReadListedTablesFiles"
    effect    = "Allow"
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = [for name in var.lake_tables : "${local.bucket_arn}/${local.table_prefix}/${name}/*"]
  }

  statement {
    sid       = "ListListedTablesFolders"
    effect    = "Allow"
    actions   = ["s3:ListBucket"]
    resources = [local.bucket_arn]

    condition {
      test     = "StringLike"
      variable = "s3:prefix"
      values   = [for name in var.lake_tables : "${local.table_prefix}/${name}/*"]
    }
  }

  statement {
    sid       = "FindTheBucket"
    effect    = "Allow"
    actions   = ["s3:GetBucketLocation"]
    resources = [local.bucket_arn]
  }
}

resource "aws_iam_role_policy" "lake_read" {
  name   = "read-listed-lake-tables"
  role   = aws_iam_role.lake_read.id
  policy = data.aws_iam_policy_document.lake_read.json
}

# --- Compute and places ---------------------------------------------------------------------

# Type and generation are pinned to what the warehouse is today (OQ-4 was measured on it);
# left unset, the import would reset both to the account's defaults.
resource "snowflake_warehouse" "this" {
  name                         = "SIGNAL_WH"
  warehouse_size               = "XSMALL"
  warehouse_type               = "STANDARD"
  generation                   = "2"
  auto_suspend                 = 60
  auto_resume                  = "true"
  initially_suspended          = true
  statement_timeout_in_seconds = 300
  comment                      = "The project's only warehouse. Capped by the account resource monitor."
}

resource "snowflake_database" "this" {
  name    = local.database
  comment = "Will I have signal out there? (${var.env}). Names proposed in OQ-21."
}

resource "snowflake_schema" "lake" {
  database = snowflake_database.this.name
  name     = "LAKE"
  comment  = "Read-only Iceberg tables over the lake, refreshed by the nightly run."
}

resource "snowflake_schema" "marts" {
  database = snowflake_database.this.name
  name     = "MARTS"
  comment  = "dbt marts built in Snowflake (C15 part 3)."
}

# --- Reading the lake -----------------------------------------------------------------------

resource "snowflake_external_volume" "lake" {
  name         = "${local.database}_LAKE"
  allow_writes = "false"
  comment      = "The ${var.env} lake's warehouse/ folder. Snowflake never writes to it."

  storage_location {
    storage_location_name   = "lake-${local.region}"
    storage_provider        = "S3"
    storage_base_url        = "s3://${var.lake_bucket_name}/warehouse/"
    storage_aws_role_arn    = local.role_arn
    storage_aws_external_id = local.volume_external_id
  }

  depends_on = [aws_iam_role_policy.lake_read]
}

resource "snowflake_catalog_integration_iceberg_rest" "glue" {
  name              = "${local.database}_GLUE"
  enabled           = true
  catalog_namespace = var.glue_database_name
  comment           = "Glue's Iceberg REST endpoint for ${var.glue_database_name}."

  rest_config {
    catalog_uri      = "https://glue.${local.region}.amazonaws.com/iceberg"
    catalog_api_type = "AWS_GLUE"
    catalog_name     = local.account_id
  }

  sigv4_rest_authentication {
    sigv4_iam_role       = local.role_arn
    sigv4_signing_region = local.region
    sigv4_external_id    = local.catalog_external_id
  }

  depends_on = [aws_iam_role_policy.lake_read]
}

resource "snowflake_iceberg_table_from_rest" "lake" {
  for_each = toset(var.lake_tables)

  database           = snowflake_database.this.name
  schema             = snowflake_schema.lake.name
  name               = upper(each.key)
  catalog            = snowflake_catalog_integration_iceberg_rest.glue.name
  catalog_namespace  = var.glue_database_name
  catalog_table_name = each.key
  external_volume    = snowflake_external_volume.lake.name
  auto_refresh       = "false"
  comment            = "${var.glue_database_name}.${each.key} in the lake. Refreshed by the nightly run."
}

# --- The box's user and role ----------------------------------------------------------------

resource "snowflake_account_role" "refresh" {
  name    = local.refresh_role
  comment = "The nightly run: refreshes the LAKE tables and counts their rows."
}

# Under SYSADMIN, so Terraform's apply role (which holds SYSADMIN) can still change what the
# refresh role owns.
resource "snowflake_grant_account_role" "refresh_to_sysadmin" {
  role_name        = snowflake_account_role.refresh.name
  parent_role_name = "SYSADMIN"
}

resource "snowflake_service_user" "box" {
  name              = local.box_user
  comment           = "The ${var.env} session box. Signs in with a key pair; the private key is in Parameter Store."
  rsa_public_key    = var.box_public_key
  default_role      = snowflake_account_role.refresh.name
  default_warehouse = snowflake_warehouse.this.name
}

resource "snowflake_grant_account_role" "refresh_to_box" {
  role_name = snowflake_account_role.refresh.name
  user_name = snowflake_service_user.box.name
}

# ALTER ICEBERG TABLE ... REFRESH needs ownership of the table. The type must be ICEBERG TABLE:
# Snowflake accepts ON TABLE too, but SHOW GRANTS reports the grant as ICEBERG_TABLE, and the
# provider then cannot find a TABLE grant and drops it from state.
resource "snowflake_grant_ownership" "lake_table" {
  for_each = snowflake_iceberg_table_from_rest.lake

  account_role_name   = snowflake_account_role.refresh.name
  outbound_privileges = "COPY"

  on {
    object_type = "ICEBERG TABLE"
    object_name = "${local.database}.LAKE.${each.value.name}"
  }
}

locals {
  account_objects = {
    warehouse           = { type = "WAREHOUSE", name = snowflake_warehouse.this.name }
    database            = { type = "DATABASE", name = snowflake_database.this.name }
    external_volume     = { type = "EXTERNAL VOLUME", name = snowflake_external_volume.lake.name }
    catalog_integration = { type = "INTEGRATION", name = snowflake_catalog_integration_iceberg_rest.glue.name }
  }
}

resource "snowflake_grant_privileges_to_account_role" "refresh" {
  for_each = merge(
    { for key, object in local.account_objects : key => object },
    { lake_schema = { type = "SCHEMA", name = "${local.database}.LAKE" } },
  )

  account_role_name = snowflake_account_role.refresh.name
  privileges        = ["USAGE"]

  dynamic "on_account_object" {
    for_each = each.value.type == "SCHEMA" ? [] : [each.value]
    content {
      object_type = on_account_object.value.type
      object_name = on_account_object.value.name
    }
  }

  dynamic "on_schema" {
    for_each = each.value.type == "SCHEMA" ? [each.value] : []
    content {
      schema_name = on_schema.value.name
    }
  }

  depends_on = [snowflake_schema.lake]
}

# --- The read-only role Terraform plans sign in as -----------------------------------------
# A plan refreshes every object, so it must see them; it must change nothing.

resource "snowflake_grant_privileges_to_account_role" "plan" {
  for_each = merge(
    {
      # USAGE because the provider reads a warehouse with SHOW PARAMETERS IN WAREHOUSE, which
      # MONITOR does not allow. The role still reads no table data (REFERENCES only).
      warehouse           = { type = "WAREHOUSE", name = snowflake_warehouse.this.name, privileges = ["MONITOR", "USAGE"] }
      database            = { type = "DATABASE", name = snowflake_database.this.name, privileges = ["USAGE"] }
      external_volume     = { type = "EXTERNAL VOLUME", name = snowflake_external_volume.lake.name, privileges = ["USAGE"] }
      catalog_integration = { type = "INTEGRATION", name = snowflake_catalog_integration_iceberg_rest.glue.name, privileges = ["USAGE"] }
    },
    {
      lake_schema  = { type = "SCHEMA", name = "${local.database}.LAKE", privileges = ["USAGE"] }
      marts_schema = { type = "SCHEMA", name = "${local.database}.MARTS", privileges = ["USAGE"] }
    },
  )

  account_role_name = var.terraform_plan_role
  privileges        = each.value.privileges

  dynamic "on_account_object" {
    for_each = each.value.type == "SCHEMA" ? [] : [each.value]
    content {
      object_type = on_account_object.value.type
      object_name = on_account_object.value.name
    }
  }

  dynamic "on_schema" {
    for_each = each.value.type == "SCHEMA" ? [each.value] : []
    content {
      schema_name = on_schema.value.name
    }
  }

  depends_on = [snowflake_schema.lake, snowflake_schema.marts]
}

resource "snowflake_grant_privileges_to_account_role" "plan_tables" {
  for_each = snowflake_iceberg_table_from_rest.lake

  account_role_name = var.terraform_plan_role
  privileges        = ["REFERENCES"]

  on_schema_object {
    object_type = "ICEBERG TABLE"
    object_name = "${local.database}.LAKE.${each.value.name}"
  }

  depends_on = [snowflake_grant_ownership.lake_table]
}
