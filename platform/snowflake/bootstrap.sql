-- One-time Snowflake setup that Terraform cannot do for itself (C15 part 2, ADR 0015).
-- Run as ACCOUNTADMIN in a Snowsight SQL file, one statement at a time (Ctrl+Enter).
-- Replace each <...> with the key on one line, without its BEGIN and END lines. The private
-- keys go to Parameter Store, never here:
--   /portfolio/live/signal/snowflake-terraform-plan-key
--   /portfolio/live/signal/snowflake-terraform-apply-key
-- Every statement can run again without harm.
USE ROLE ACCOUNTADMIN;

-- 1. Account-wide guards. Only ACCOUNTADMIN can make a resource monitor.
CREATE RESOURCE MONITOR IF NOT EXISTS SIGNAL_MONTHLY_CAP
  WITH CREDIT_QUOTA = 3 FREQUENCY = MONTHLY START_TIMESTAMP = IMMEDIATELY
  TRIGGERS ON 80 PERCENT DO NOTIFY ON 100 PERCENT DO SUSPEND;
ALTER ACCOUNT SET RESOURCE_MONITOR = SIGNAL_MONTHLY_CAP;
ALTER ACCOUNT SET STATEMENT_TIMEOUT_IN_SECONDS = 600;

-- 2. The apply role makes the warehouse, database, volume, catalog, tables, the box's role and
--    user, and their grants. SYSADMIN owns the objects' tree; SECURITYADMIN makes users and
--    roles and grants; the two account privileges make the volume and the catalog integration.
CREATE ROLE IF NOT EXISTS SIGNAL_TERRAFORM_APPLY COMMENT = 'Terraform apply for C15, after the live GitHub environment approves.';
GRANT ROLE SYSADMIN TO ROLE SIGNAL_TERRAFORM_APPLY;
GRANT ROLE SECURITYADMIN TO ROLE SIGNAL_TERRAFORM_APPLY;
GRANT CREATE INTEGRATION ON ACCOUNT TO ROLE SIGNAL_TERRAFORM_APPLY;
GRANT CREATE EXTERNAL VOLUME ON ACCOUNT TO ROLE SIGNAL_TERRAFORM_APPLY;
GRANT ROLE SIGNAL_TERRAFORM_APPLY TO ROLE ACCOUNTADMIN;

-- 3. The plan role sees and changes nothing by itself. Terraform grants it USAGE, MONITOR or
--    REFERENCES on what it makes; these two account privileges let it read users and roles.
CREATE ROLE IF NOT EXISTS SIGNAL_TERRAFORM_PLAN COMMENT = 'Terraform plan for C15 on pull requests. Read only.';
GRANT MONITOR USER ON ACCOUNT TO ROLE SIGNAL_TERRAFORM_PLAN;
GRANT MONITOR ROLE ON ACCOUNT TO ROLE SIGNAL_TERRAFORM_PLAN;
GRANT ROLE SIGNAL_TERRAFORM_PLAN TO ROLE ACCOUNTADMIN;

-- 4. SIGNAL_WH was made by hand for the OQ-4 check. Terraform takes it over, so the apply role
--    owns it and the plan role may see it. The plan role also needs USAGE: the provider reads a
--    warehouse with SHOW PARAMETERS IN WAREHOUSE, which MONITOR does not allow. It still reads
--    no table data (REFERENCES only), and the resource monitor caps any spend.
GRANT OWNERSHIP ON WAREHOUSE SIGNAL_WH TO ROLE SIGNAL_TERRAFORM_APPLY COPY CURRENT GRANTS;
GRANT MONITOR ON WAREHOUSE SIGNAL_WH TO ROLE SIGNAL_TERRAFORM_PLAN;
GRANT USAGE ON WAREHOUSE SIGNAL_WH TO ROLE SIGNAL_TERRAFORM_PLAN;

-- 5. The two Terraform users. Service users have no password; they sign in with a key pair.
CREATE USER IF NOT EXISTS SIGNAL_TERRAFORM_APPLY
  TYPE = SERVICE
  RSA_PUBLIC_KEY = '<apply public key>'
  DEFAULT_ROLE = SIGNAL_TERRAFORM_APPLY
  COMMENT = 'GitHub Actions: terraform apply for live.';
GRANT ROLE SIGNAL_TERRAFORM_APPLY TO USER SIGNAL_TERRAFORM_APPLY;
-- Creating an Iceberg table reads its metadata on a warehouse, and the provider names none.
ALTER USER SIGNAL_TERRAFORM_APPLY SET DEFAULT_WAREHOUSE = SIGNAL_WH;

CREATE USER IF NOT EXISTS SIGNAL_TERRAFORM_PLAN
  TYPE = SERVICE
  RSA_PUBLIC_KEY = '<plan public key>'
  DEFAULT_ROLE = SIGNAL_TERRAFORM_PLAN
  COMMENT = 'GitHub Actions: terraform plan for live on pull requests.';
GRANT ROLE SIGNAL_TERRAFORM_PLAN TO USER SIGNAL_TERRAFORM_PLAN;

-- 6. Check that the plan role reads users and grants without owning them. Secondary roles are
--    turned off so only the plan role's own privileges count. Each statement must return rows.
USE ROLE SIGNAL_TERRAFORM_PLAN;
USE SECONDARY ROLES NONE;
DESCRIBE USER SIGNAL_TERRAFORM_APPLY;
SHOW GRANTS TO ROLE SIGNAL_TERRAFORM_APPLY;
SHOW PARAMETERS IN USER SIGNAL_TERRAFORM_APPLY;
SHOW WAREHOUSES LIKE 'SIGNAL_WH';
USE ROLE ACCOUNTADMIN;
USE SECONDARY ROLES ALL;
