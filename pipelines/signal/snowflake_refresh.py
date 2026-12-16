"""Refresh Snowflake's LAKE tables after the nightly run (C15 part 2, ADR 0015, OQ-4).

Snowflake reads the lake's Iceberg tables through Glue with auto-refresh off, so it sees a new
night only after ``ALTER ICEBERG TABLE ... REFRESH``. The step refreshes every table, then
checks that Snowflake counts the rows of the lake's current Iceberg snapshot. A table that
differs fails the step, which files an incident and emails like any task; the trail page was
published before, so it is never held back.

Snowflake is live only (dev stays on DuckDB). The box signs in as the service user
``SIGNAL_<ENV>_BOX`` with a key pair; the private key and the account identifier are read from
Parameter Store when the step runs.
"""

import json
import re
from collections.abc import Callable, Iterable

BOX_KEY_PARAMETER = "/portfolio/<env>/signal/snowflake-box-key"
ACCOUNT_PARAMETER = "/portfolio/<env>/signal/snowflake-account"

# The same list as lake_tables in platform/terraform/envs/live/main.tf (a test keeps them equal).
LAKE_TABLES = ("orbit_changed_satellite",)

WAREHOUSE = "SIGNAL_WH"
_PLAIN_NAME = re.compile(r"^[a-z][a-z0-9_]*$")


class SnowflakeLakeMismatch(Exception):
    """Snowflake counts different rows from the lake after a refresh."""


def lake_total_records(glue, s3, glue_database: str, table: str) -> int:  # noqa: ANN001
    """Return the row count of ``table``'s current Iceberg snapshot, read from its metadata file.

    ``glue`` and ``s3`` are boto3 clients. A table with no snapshot yet has no rows.
    """
    location = glue.get_table(DatabaseName=glue_database, Name=table)["Table"]["Parameters"][
        "metadata_location"
    ]
    bucket, key = location.removeprefix("s3://").split("/", 1)
    metadata = json.load(s3.get_object(Bucket=bucket, Key=key)["Body"])
    current = metadata.get("current-snapshot-id", -1)
    for snapshot in metadata.get("snapshots") or []:
        if snapshot["snapshot-id"] == current:
            return int(snapshot["summary"]["total-records"])
    return 0


def refresh_snowflake(
    cursor, glue, s3, *, database: str, glue_database: str, tables: Iterable[str]
) -> dict:  # noqa: ANN001
    """Refresh each table in ``database``.LAKE, then compare its count with the lake's.

    Every table is refreshed and checked before a mismatch is raised, so one bad table does not
    leave the others stale. ``cursor`` is a Snowflake cursor.
    """
    tables = list(tables)
    for name in tables:
        if not _PLAIN_NAME.fullmatch(name):
            raise ValueError(f"not a plain lake table name: {name!r}")

    counts = {}
    mismatches = []
    for name in tables:
        qualified = f"{database}.LAKE.{name.upper()}"
        cursor.execute(f"ALTER ICEBERG TABLE {qualified} REFRESH")
        snowflake_rows = cursor.execute(f"SELECT COUNT(*) FROM {qualified}").fetchone()[0]
        lake_rows = lake_total_records(glue, s3, glue_database, name)
        counts[name] = snowflake_rows
        if snowflake_rows != lake_rows:
            mismatches.append(f"{name}: Snowflake {snowflake_rows}, lake {lake_rows}")

    if mismatches:
        raise SnowflakeLakeMismatch(
            "Snowflake differs from the lake after the refresh: " + "; ".join(mismatches)
        )
    return {"tables": counts}


def run_refresh(env: str, *, connect: Callable, ssm, glue, s3) -> dict:  # noqa: ANN001
    """Sign in as the box's Snowflake user and refresh the LAKE tables. Live only.

    ``connect`` takes ``account``, ``user``, ``private_key_pem``, ``role`` and ``warehouse`` and
    returns a Snowflake connection (``connect_with_key`` on the box).
    """
    if env != "live":
        return {"skipped": "Snowflake is live only"}

    def parameter(path: str) -> str:
        name = path.replace("<env>", env)
        return ssm.get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]

    prefix = f"SIGNAL_{env.upper()}"
    connection = connect(
        account=parameter(ACCOUNT_PARAMETER),
        user=f"{prefix}_BOX",
        private_key_pem=parameter(BOX_KEY_PARAMETER),
        role=f"{prefix}_REFRESH",
        warehouse=WAREHOUSE,
    )
    try:
        cursor = connection.cursor()
        try:
            return refresh_snowflake(
                cursor,
                glue,
                s3,
                database=prefix,
                glue_database=f"portfolio_{env}",
                tables=LAKE_TABLES,
            )
        finally:
            cursor.close()
    finally:
        connection.close()


def connect_with_key(*, account: str, user: str, private_key_pem: str, role: str, warehouse: str):  # noqa: ANN201
    """Open a Snowflake connection with key-pair sign-in. The Airflow image has the connector."""
    import snowflake.connector
    from cryptography.hazmat.primitives import serialization

    key = serialization.load_pem_private_key(private_key_pem.encode(), password=None)
    return snowflake.connector.connect(
        account=account,
        user=user,
        private_key=key.private_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ),
        role=role,
        warehouse=warehouse,
        application="will-i-have-signal-out-there",
        login_timeout=60,
        network_timeout=300,
    )
