"""Tests for the nightly Snowflake refresh (C15 part 2, ADR 0015, OQ-4).

After the lake is written, the step refreshes each Iceberg table in SIGNAL_<ENV>.LAKE and checks
that Snowflake counts the same rows as the lake's current Iceberg snapshot. Snowflake, Glue and
S3 are fakes here; the real sign-in is checked by the image smoke test and the first live night.
"""

import io
import json
import re
from pathlib import Path

import pytest
from snowflake_refresh import (
    BOX_KEY_PARAMETER,
    LAKE_TABLES,
    SnowflakeLakeMismatch,
    lake_total_records,
    refresh_snowflake,
    run_refresh,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


class FakeCursor:
    """Answers COUNT(*) from ``counts`` (by table), records every statement."""

    def __init__(self, counts: dict[str, int]):
        self.counts = counts
        self.statements: list[str] = []
        self._result = None

    def execute(self, sql: str) -> "FakeCursor":
        self.statements.append(sql)
        match = re.fullmatch(r"SELECT COUNT\(\*\) FROM SIGNAL_LIVE\.LAKE\.(\w+)", sql)
        self._result = (self.counts[match.group(1)],) if match else None
        return self

    def fetchone(self):  # noqa: ANN201
        return self._result

    def close(self) -> None:
        pass


class FakeGlue:
    def __init__(self, locations: dict[str, str]):
        self.locations = locations

    def get_table(self, DatabaseName, Name):  # noqa: N803 (boto3's argument names)
        return {
            "Table": {"Parameters": {"metadata_location": self.locations[f"{DatabaseName}.{Name}"]}}
        }


class FakeS3:
    def __init__(self, objects: dict[str, dict]):
        self.objects = objects

    def get_object(self, Bucket, Key):  # noqa: N803 (boto3's argument names)
        return {"Body": io.BytesIO(json.dumps(self.objects[f"s3://{Bucket}/{Key}"]).encode())}


def _metadata(current: int, totals: dict[int, int]) -> dict:
    return {
        "current-snapshot-id": current,
        "snapshots": [
            {"snapshot-id": snapshot, "summary": {"total-records": str(total)}}
            for snapshot, total in totals.items()
        ],
    }


LOCATION = (
    "s3://lake/warehouse/portfolio_live.db/orbit_changed_satellite/metadata/00040.metadata.json"
)


def _lake(total: int) -> tuple[FakeGlue, FakeS3]:
    glue = FakeGlue({"portfolio_live.orbit_changed_satellite": LOCATION})
    s3 = FakeS3({LOCATION: _metadata(2, {1: 273663, 2: total})})
    return glue, s3


# --- Reading the lake's count ---------------------------------------------------------------


def test_the_lake_count_is_the_current_snapshots_total():
    glue = FakeGlue({"portfolio_live.t": LOCATION})
    # The current snapshot is not the last one listed: an older snapshot can be listed after it.
    s3 = FakeS3({LOCATION: _metadata(7, {7: 284614, 9: 1})})

    assert lake_total_records(glue, s3, "portfolio_live", "t") == 284614


def test_a_table_with_no_snapshot_yet_counts_zero():
    glue = FakeGlue({"portfolio_live.t": LOCATION})
    s3 = FakeS3({LOCATION: {"current-snapshot-id": -1, "snapshots": []}})

    assert lake_total_records(glue, s3, "portfolio_live", "t") == 0


# --- Refreshing and checking ----------------------------------------------------------------


def test_each_table_is_refreshed_before_it_is_counted():
    cursor = FakeCursor({"ORBIT_CHANGED_SATELLITE": 284614})
    glue, s3 = _lake(284614)

    refresh_snowflake(
        cursor,
        glue,
        s3,
        database="SIGNAL_LIVE",
        glue_database="portfolio_live",
        tables=["orbit_changed_satellite"],
    )

    assert cursor.statements == [
        "ALTER ICEBERG TABLE SIGNAL_LIVE.LAKE.ORBIT_CHANGED_SATELLITE REFRESH",
        "SELECT COUNT(*) FROM SIGNAL_LIVE.LAKE.ORBIT_CHANGED_SATELLITE",
    ]


def test_matching_counts_return_each_tables_rows():
    cursor = FakeCursor({"ORBIT_CHANGED_SATELLITE": 284614})
    glue, s3 = _lake(284614)

    result = refresh_snowflake(
        cursor,
        glue,
        s3,
        database="SIGNAL_LIVE",
        glue_database="portfolio_live",
        tables=["orbit_changed_satellite"],
    )

    assert result == {"tables": {"orbit_changed_satellite": 284614}}


def test_a_count_that_differs_from_the_lake_fails_the_step_with_both_counts():
    cursor = FakeCursor({"ORBIT_CHANGED_SATELLITE": 273663})
    glue, s3 = _lake(284614)

    with pytest.raises(
        SnowflakeLakeMismatch, match=r"orbit_changed_satellite: Snowflake 273663, lake 284614"
    ):
        refresh_snowflake(
            cursor,
            glue,
            s3,
            database="SIGNAL_LIVE",
            glue_database="portfolio_live",
            tables=["orbit_changed_satellite"],
        )


def test_every_table_is_refreshed_and_checked_before_a_mismatch_is_reported():
    locations = {
        f"portfolio_live.{name}": f"s3://lake/{name}.json" for name in ("a_table", "b_table")
    }
    s3 = FakeS3(
        {f"s3://lake/{name}.json": _metadata(1, {1: 10}) for name in ("a_table", "b_table")}
    )
    cursor = FakeCursor({"A_TABLE": 9, "B_TABLE": 8})

    with pytest.raises(SnowflakeLakeMismatch) as raised:
        refresh_snowflake(
            cursor,
            FakeGlue(locations),
            s3,
            database="SIGNAL_LIVE",
            glue_database="portfolio_live",
            tables=["a_table", "b_table"],
        )

    assert "a_table" in str(raised.value) and "b_table" in str(raised.value)
    assert sum("REFRESH" in sql for sql in cursor.statements) == 2


@pytest.mark.parametrize("name", ["orbit; DROP TABLE x", "Orbit", "a.b", ""])
def test_a_table_name_that_is_not_a_plain_lake_name_is_refused(name):
    with pytest.raises(ValueError, match="table name"):
        refresh_snowflake(
            FakeCursor({}),
            FakeGlue({}),
            FakeS3({}),
            database="SIGNAL_LIVE",
            glue_database="portfolio_live",
            tables=[name],
        )


# --- The whole step -------------------------------------------------------------------------


class FakeSsm:
    def __init__(self, values: dict[str, str]):
        self.values = values
        self.calls = []

    def get_parameter(self, Name, WithDecryption):  # noqa: N803 (boto3's argument names)
        self.calls.append((Name, WithDecryption))
        return {"Parameter": {"Value": self.values[Name]}}


def test_outside_live_the_step_does_nothing_and_never_signs_in():
    def connect(**_):  # noqa: ANN003, ANN202
        raise AssertionError("must not sign in outside live")

    assert run_refresh(
        "dev", connect=connect, ssm=FakeSsm({}), glue=FakeGlue({}), s3=FakeS3({})
    ) == {"skipped": "Snowflake is live only"}


def test_in_live_the_box_signs_in_with_its_key_and_account_from_parameter_store():
    ssm = FakeSsm(
        {
            "/portfolio/live/signal/snowflake-account": "ORG-ACCOUNT",
            BOX_KEY_PARAMETER.replace("<env>", "live"): "fake-pem-for-tests",
        }
    )
    signed_in = {}
    cursor = FakeCursor({name.upper(): 5 for name in LAKE_TABLES})

    class Connection:
        def cursor(self):  # noqa: ANN202
            return cursor

        def close(self) -> None:
            signed_in["closed"] = True

    def connect(**settings):  # noqa: ANN003, ANN202
        signed_in.update(settings)
        return Connection()

    locations = {f"portfolio_live.{name}": f"s3://lake/{name}.json" for name in LAKE_TABLES}
    s3 = FakeS3({f"s3://lake/{name}.json": _metadata(1, {1: 5}) for name in LAKE_TABLES})

    result = run_refresh("live", connect=connect, ssm=ssm, glue=FakeGlue(locations), s3=s3)

    assert result == {"tables": {name: 5 for name in LAKE_TABLES}}
    assert signed_in["account"] == "ORG-ACCOUNT"
    assert signed_in["user"] == "SIGNAL_LIVE_BOX"
    assert signed_in["private_key_pem"] == "fake-pem-for-tests"
    assert signed_in["role"] == "SIGNAL_LIVE_REFRESH" and signed_in["warehouse"] == "SIGNAL_WH"
    assert signed_in["closed"] is True
    assert all(decrypted for _, decrypted in ssm.calls)


def test_the_box_refreshes_exactly_the_tables_terraform_makes():
    main_tf = (REPO_ROOT / "platform" / "terraform" / "envs" / "live" / "main.tf").read_text(
        encoding="utf-8"
    )
    listed = re.search(r"lake_tables\s*=\s*\[([^\]]*)\]", main_tf).group(1)

    assert tuple(re.findall(r'"([a-z0-9_]+)"', listed)) == LAKE_TABLES
