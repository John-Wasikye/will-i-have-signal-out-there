locals {
  env = "dev"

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

# Dev has no nightly schedule, so no pipeline is watched for a missed run. A run I start by
# hand still emails me when it fails.
module "alerts" {
  source = "../../modules/alerts"

  env          = local.env
  alert_emails = var.alert_emails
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

  # The NFL project's Terraform owns the account's GitHub OIDC provider. See envs/live.
  create_oidc_provider = false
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

  # Dev has no box (2026-12-14): nothing was ever installed there, and a stopped box still pays
  # for its 50 GB disk, about $4 a month. Set true to build a fresh one, then install it.
  enabled = false
}

module "site" {
  source = "../../modules/site"

  env                         = local.env
  bucket_regional_domain_name = module.storage.bucket_regional_domain_names["site"]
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
# dev GitHub environment. See .github/workflows/README.md.
module "github_roles" {
  source = "../../modules/github_roles"

  env              = local.env
  github_repo      = var.github_repo
  site_bucket_arn  = module.storage.bucket_arns["site"]
  distribution_arn = module.site.distribution_arn
  registry_arn     = module.registry.repository_arn

  # The NFL project (nfl-player-performance) runs in the same AWS account. Its resources are
  # named nfl-* or jw-nfl-*, apart from its two GitHub roles and its CloudFront distribution.
  protected_names = ["nfl-"]
  protected_arns = [
    "arn:aws:iam::*:role/github-plan",
    "arn:aws:iam::*:role/github-deploy",
    "arn:aws:cloudfront::*:distribution/E1OZ5WDKRFMJ25",
  ]
}
