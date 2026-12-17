# snowflake

Snowflake reads the lake's Iceberg tables through the Glue Iceberg REST catalog (C15, ADR 0015). OQ-4 proved this setup on Dec 16, 2026.

What it makes:

- An AWS role, `portfolio-<env>-snowflake-lake-read`, that only Snowflake's IAM user can assume, with one of two external IDs. It reads only the listed tables in Glue and their files in the lake.
- The warehouse `SIGNAL_WH` (X-Small, suspends after 60 seconds, stops any query after 300 seconds), the database `SIGNAL_<ENV>`, and the schemas `LAKE` and `MARTS`.
- A read-only external volume over the lake's `warehouse/` folder, and a catalog integration for Glue.
- One Iceberg table in `LAKE` for each name in `lake_tables`. Auto-refresh is off, so the nightly `refresh_snowflake` step decides when Snowflake moves forward.
- The role `SIGNAL_<ENV>_REFRESH`, which owns the lake tables (a refresh needs ownership) and may use the warehouse, the database, `LAKE`, the volume and the catalog. It sits under `SYSADMIN`.
- The service user `SIGNAL_<ENV>_BOX`, which signs in with a key pair. Its private key is in Parameter Store and never passes through Terraform.
- Read-only grants for the role that Terraform plans sign in as.

What it does not make: the Terraform users and their roles, the 3-credit resource monitor and the account's statement timeout. These need `ACCOUNTADMIN`, so `platform/snowflake/bootstrap.sql` makes them, once, by hand.

The provider is pinned to exactly 2.24.0, because `snowflake_iceberg_table_from_rest` is a preview feature of the provider. The root module turns that preview on and nothing else.

Tests: `terraform init -backend=false`, then `terraform test`. They use a mock Snowflake provider and make no AWS or Snowflake calls.
