locals {
  env = "live"

  tags = {
    Project     = "will-i-have-signal-out-there"
    Environment = local.env
    ManagedBy   = "terraform"
  }
}

module "storage" {
  source = "../../modules/storage"

  env              = local.env
  size_alarm_bytes = var.size_alarm_bytes

  # Only this distribution can read the site bucket.
  site_distribution_arn = module.site.distribution_arn
  alarm_actions         = [module.alerts.topic_arn]
}

# Live runs every night, so every pipeline is watched for a missed run.
module "alerts" {
  source = "../../modules/alerts"

  env               = local.env
  alert_emails      = var.alert_emails
  watched_pipelines = var.pipeline_names
}

module "catalog" {
  source = "../../modules/catalog"

  env = local.env
}

module "visitor_data" {
  source = "../../modules/visitor_data"

  env = local.env
}

module "parameters" {
  source = "../../modules/parameters"

  env = local.env
}

module "iam" {
  source = "../../modules/iam"

  env                        = local.env
  github_repo                = var.github_repo
  pipeline_names             = var.pipeline_names
  raw_bucket_arn             = module.storage.bucket_arns["raw"]
  lake_bucket_arn            = module.storage.bucket_arns["lake"]
  glue_database_name         = module.catalog.database_name
  parameter_read_policy_json = module.parameters.read_policy_json

  # The account's GitHub OIDC provider already exists: the NFL project's Terraform
  # (nfl-player-performance, infra/github.tf) created it, and an account can have only one.
  # Both environments trust it and neither creates it.
  create_oidc_provider = false
}

# The budget is account-wide, so it is created only from the live configuration.
module "budget" {
  source = "../../modules/budget"

  limit_usd    = var.budget_limit_usd
  alert_emails = var.alert_emails
}

# The CloudTrail trail is account-wide too, so it is created only here. It logs dev and live.
module "audit_trail" {
  source = "../../modules/audit_trail"

  alarm_actions = [module.alerts.topic_arn]
}

module "box_iam" {
  source = "../../modules/box_iam"

  env                        = local.env
  site_bucket_arn            = module.storage.bucket_arns["site"]
  data_access_policy_json    = module.iam.data_access_policy_json
  parameter_read_policy_json = module.parameters.read_policy_json
  registry_arn               = module.registry.repository_arn
  alert_policy_json          = module.alerts.publish_policy_json
}

module "session_box" {
  source = "../../modules/session_box"

  env                   = local.env
  ami_id                = var.box_ami_id
  subnet_id             = var.box_subnet_id
  security_group_ids    = var.box_security_group_ids
  instance_profile_name = module.box_iam.instance_profile_name
  scheduler_role_arn    = module.box_iam.scheduler_role_arn
  schedule_enabled      = true
}

module "site" {
  source = "../../modules/site"

  env                         = local.env
  bucket_regional_domain_name = module.storage.bucket_regional_domain_names["site"]

  # Phase 2: the certificate is issued (its validation record is in Cloudflare), so CloudFront
  # serves the site under the domain. The serving API allows it through module.site.origins.
  site_domain   = "signal.johnwasikye.com"
  attach_domain = true
}

module "serving" {
  source = "../../modules/serving"

  env               = local.env
  published_bucket  = module.storage.bucket_names["site"]
  lambda_zip_path   = var.lambda_zip_path
  lambda_zip_sha256 = var.lambda_zip_sha256
  allowed_origins   = module.site.origins

  # The account's whole Lambda limit is 10, shared by dev and live, and AWS keeps 10
  # unreserved, so no reservation can be set. The account limit is the cap until AWS raises it.
  reserved_concurrency = null
}

module "registry" {
  source = "../../modules/registry"

  env = local.env
}

# Roles that the GitHub workflows use: plan on pull requests, apply and deploy from the
# live GitHub environment. See .github/workflows/README.md.
module "github_roles" {
  source = "../../modules/github_roles"

  env              = local.env
  github_repo      = var.github_repo
  site_bucket_arn  = module.storage.bucket_arns["site"]
  distribution_arn = module.site.distribution_arn
  registry_arn     = module.registry.repository_arn

  # The NFL project (nfl-player-performance) runs in the same AWS account. Its resources are
  # named nfl-* or jw-nfl-*, apart from its two GitHub roles and its CloudFront distribution.
  # The plan signs in to Snowflake as a read-only user (C15); its key is the one value it may read.
  plan_readable_parameters = ["/portfolio/live/signal/snowflake-terraform-plan-key"]

  protected_names = ["nfl-"]
  protected_arns = [
    "arn:aws:iam::*:role/github-plan",
    "arn:aws:iam::*:role/github-deploy",
    "arn:aws:cloudfront::*:distribution/E1OZ5WDKRFMJ25",
  ]
}

# Snowflake reads the lake's Iceberg tables through Glue (C15, ADR 0015). Live only: dev stays
# on DuckDB. Part 3 adds the tables its dbt models read.
module "snowflake" {
  source = "../../modules/snowflake"

  env                    = local.env
  lake_bucket_name       = module.storage.bucket_names["lake"]
  glue_database_name     = module.catalog.database_name
  lake_tables            = ["orbit_changed_satellite"]
  snowflake_iam_user_arn = var.snowflake_iam_user_arn
  box_public_key         = "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA4rNkI9l1f7GV8JN0fE45K+w65ljIepGvZx9AhSGDKahzHCx7w8zcGF3k3GmweUXpFfvUY+cKN8oTfvQDEadp7nrwx3Td8RFkWIXAPwLZVqfO0UjiompZSd16TAT0rU2e25UlEjJ5j30UOLzyvhrcZfKykDhsxk4cMvr8hM1lT87V2kc+/rSPcBh4No4sa0gbtvZxsGFvwJ0FZ3JGBkvp8Z4P3z4TdgIysDFJXmGGVu1dD3NCzu+aChOxq3gsim3W8R2SgN1SbldIoxWs9eyC39WK0tCLMz4dJVV7K/Ci+X6ALGl/Vubn/C+4InvL56MbIAObNMcRrsjbCsoBENPLRQIDAQAB"
}

# SIGNAL_WH was made by hand for the OQ-4 check (Dec 15, 2026); Terraform takes it over.
import {
  to = module.snowflake.snowflake_warehouse.this
  id = "\"SIGNAL_WH\""
}
