"""Phase A nightly DAG: satellites (C1, C8, C2), trails (C3, C4) and windows (C5), design doc 8.1.

The orbit steps run in order: pull CelesTrak (or reuse a pull from the last 2 hours), check the
file against its contract, load ``celestrak_gp``, then select the Direct-to-Cell satellites.
The trail step does not need the orbits, so it runs beside them, and loads only when the NPS
pages changed (ADR 0028). The terrain horizons (C4) follow the trails and are computed only for
trail points that have none yet. The satellite windows (C5) wait for both the selected satellites
and the horizons, and cover 26 hours from the run's scheduled time (ADR 0019). The dbt marts (C7)
wait for the windows and the coverage flags. The gate and publisher (C9, C10) come last, and a
failed check leaves the files already live in place. A task that fails
tries twice more, then records an incident and
sends an email, the same as the skeleton.

The report copy (C23) follows the trails, because its mapped-area rule needs the trail points;
nothing published waits for it.

The Ookla tiles (C13) load last, after a good publish, because only the confidence model (C17)
reads them; after a failed night they load on the next one. Most nights the step finds its
quarter already loaded and ends without starting Spark.

The orbit stream (C14) runs last too: ``publish_orbit_updates`` writes the night's new element sets
to Kafka, then ``find_changed_satellites`` reads them with an availableNow streaming job. Both wait
for a good publish, so they never delay the page.

Snowflake (C15) refreshes last, after every task that writes the lake, and checks its counts
against the lake's. Live only; in dev the step does nothing.

The DAG only wires tasks together. The logic lives in pipelines/signal/signal_nightly.py.
"""

from __future__ import annotations

import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import alerts
import orbit_stream
import sample_flow
import signal_nightly
import snowflake_refresh
import trail_publish
from airflow.sdk import dag, task
from dbt_runner import run_dbt
from incidents import record_failure
from sample_iceberg_job import build_spark_session
from timeutil import require_utc

WAREHOUSE = os.environ.get("PLATFORM_WAREHOUSE", "/data/warehouse")
USE_GLUE = os.environ.get("PLATFORM_USE_GLUE") == "1"
ICEBERG_NAMESPACE = os.environ.get("PLATFORM_ICEBERG_NAMESPACE", "platform")
INCIDENTS_DIR = Path(os.environ.get("PLATFORM_INCIDENTS_DIR", "/data/incidents"))
MARTS_DIR = Path(os.environ.get("PLATFORM_MARTS_DIR", "/data/marts"))
TRAIL_PUBLISHED_DIR = Path(os.environ.get("PLATFORM_TRAIL_PUBLISHED_DIR", "/data/trail-published"))
METRICS_DIR = Path(os.environ.get("PLATFORM_METRICS_DIR", "/data/metrics"))


def aws_client(service: str):  # noqa: ANN201
    """Return a boto3 client. The Airflow image provides boto3. Tests replace this function."""
    import boto3

    return boto3.client(service)


def record_failure_callback(context: dict) -> None:
    """File an incident in the lake for a task that failed, then email about it.

    The email goes out even when the incident cannot be filed. The settings are read when the
    callback runs, so a test can point them somewhere else.
    """
    try:
        record_failure(
            context,
            Path(os.environ.get("PLATFORM_INCIDENTS_DIR", str(INCIDENTS_DIR))),
            aws_client("s3"),
            os.environ["PLATFORM_LAKE_BUCKET"],
        )
    finally:
        alerts.alert_failure(
            context,
            aws_client("sns"),
            os.environ["PLATFORM_ALERT_TOPIC_ARN"],
            os.environ["PLATFORM_ENV"],
        )


def _contracts_dir() -> Path:
    return Path(os.environ["SIGNAL_CONTRACTS_DIR"])


def _run_date(dag_run, data_interval_end: datetime | None):  # noqa: ANN001, ANN202
    return sample_flow.run_end(data_interval_end, dag_run.run_after).date()


@dag(
    dag_id="signal_phase_a_nightly",
    schedule="0 10 * * *",
    start_date=datetime(2026, 10, 1, tzinfo=UTC),
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=False,
    tags=["signal"],
    default_args={
        "on_failure_callback": record_failure_callback,
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
    },
)
def signal_phase_a_nightly():
    """Nightly run of the Phase A satellite and trail steps at 10:00 UTC."""

    @task
    def pull_orbits() -> dict:
        """Pull CelesTrak, or reuse a pull from the last 2 hours; return its manifest."""
        return signal_nightly.pull_orbits(
            aws_client("s3"), os.environ["PLATFORM_RAW_BUCKET"], now_utc=datetime.now(UTC)
        )

    @task
    def check_orbit_schema(manifest: dict) -> int:
        """Stop before loading if the CelesTrak file no longer matches its contract."""
        return signal_nightly.check_orbit_schema(
            aws_client("s3"), os.environ["PLATFORM_RAW_BUCKET"], manifest, _contracts_dir()
        )

    @task
    def load_orbits(
        manifest: dict,
        dag_run=None,  # noqa: ANN001
        data_interval_end: datetime | None = None,
    ) -> int:
        """Write celestrak_gp for the run date."""
        spark = build_spark_session("signal_load_orbits", WAREHOUSE, use_glue=USE_GLUE)
        try:
            return signal_nightly.load_orbits(
                spark,
                aws_client("s3"),
                os.environ["PLATFORM_RAW_BUCKET"],
                manifest,
                _run_date(dag_run, data_interval_end),
                contracts_dir=_contracts_dir(),
                namespace=ICEBERG_NAMESPACE,
            )
        finally:
            spark.stop()

    @task
    def select_dtc(
        manifest: dict,
        dag_run=None,  # noqa: ANN001
        data_interval_end: datetime | None = None,
    ) -> dict:
        """Write dtc_satellite and dtc_disagreement for the run date."""
        spark = build_spark_session("signal_select_dtc", WAREHOUSE, use_glue=USE_GLUE)
        try:
            return signal_nightly.select_and_load_dtc(
                spark,
                aws_client("s3"),
                os.environ["PLATFORM_RAW_BUCKET"],
                manifest,
                _run_date(dag_run, data_interval_end),
                contracts_dir=_contracts_dir(),
                namespace=ICEBERG_NAMESPACE,
            )
        finally:
            spark.stop()

    @task
    def load_trails(dag_run=None, data_interval_end: datetime | None = None) -> dict:  # noqa: ANN001
        """Pull the NPS trails and load them if the pages changed since the last load.

        When the loaded trails stand in for an unavailable source, the run goes on and I get a
        warning email (OQ-45).
        """
        spark = build_spark_session("signal_load_trails", WAREHOUSE, use_glue=USE_GLUE)
        try:
            result = signal_nightly.load_trails_if_changed(
                spark,
                aws_client("s3"),
                os.environ["PLATFORM_RAW_BUCKET"],
                _run_date(dag_run, data_interval_end),
                contracts_dir=_contracts_dir(),
                namespace=ICEBERG_NAMESPACE,
                now_utc=datetime.now(UTC),
            )
        finally:
            spark.stop()
        signal_nightly.warn_if_standing_in(
            result,
            aws_client("sns"),
            os.environ["PLATFORM_ALERT_TOPIC_ARN"],
            os.environ["PLATFORM_ENV"],
        )
        return result

    @task
    def compute_horizons(dag_run=None, data_interval_end: datetime | None = None) -> dict:  # noqa: ANN001
        """Give the newest trail points their terrain horizons, unless they already have them."""
        spark = build_spark_session("signal_compute_horizons", WAREHOUSE, use_glue=USE_GLUE)
        try:
            # The four GLO-30 tiles (about 155 MB) are needed only while the step runs.
            with tempfile.TemporaryDirectory(prefix="glo30-") as work_dir:
                return signal_nightly.compute_horizons_if_needed(
                    spark,
                    aws_client("s3"),
                    os.environ["PLATFORM_RAW_BUCKET"],
                    _run_date(dag_run, data_interval_end),
                    contracts_dir=_contracts_dir(),
                    namespace=ICEBERG_NAMESPACE,
                    now_utc=datetime.now(UTC),
                    work_dir=Path(work_dir),
                )
        finally:
            spark.stop()

    @task
    def load_coverage(dag_run=None, data_interval_end: datetime | None = None) -> dict:  # noqa: ANN001
        """Load the kept FCC file and flag each trail point, if either changed."""
        spark = build_spark_session("signal_load_coverage", WAREHOUSE, use_glue=USE_GLUE)
        try:
            # The unzipped file (about 290 MB) is needed only while the step runs.
            with tempfile.TemporaryDirectory(prefix="fcc-") as work_dir:
                return signal_nightly.load_coverage_if_changed(
                    spark,
                    aws_client("s3"),
                    os.environ["PLATFORM_RAW_BUCKET"],
                    _run_date(dag_run, data_interval_end),
                    contracts_dir=_contracts_dir(),
                    namespace=ICEBERG_NAMESPACE,
                    now_utc=datetime.now(UTC),
                    work_dir=Path(work_dir),
                )
        finally:
            spark.stop()

    @task
    def compute_windows(dag_run=None, data_interval_end: datetime | None = None) -> dict:  # noqa: ANN001
        """Write the satellite windows for the next 26 hours from the run's scheduled time."""
        spark = build_spark_session("signal_compute_windows", WAREHOUSE, use_glue=USE_GLUE)
        try:
            return signal_nightly.compute_windows(
                spark,
                _run_date(dag_run, data_interval_end),
                contracts_dir=_contracts_dir(),
                namespace=ICEBERG_NAMESPACE,
                span_start_utc=sample_flow.run_end(data_interval_end, dag_run.run_after),
                run_started_utc=require_utc(dag_run.start_date, "start_date"),
                now_utc=datetime.now(UTC),
            )
        finally:
            spark.stop()

    @task
    def build_marts(dag_run=None, data_interval_end: datetime | None = None) -> dict:  # noqa: ANN001
        """Copy tonight's tables to Parquet, then build and test the dbt marts (C7)."""
        spark = build_spark_session("signal_build_marts", WAREHOUSE, use_glue=USE_GLUE)
        with tempfile.TemporaryDirectory(prefix="dbt-") as folder:
            work_dir = Path(folder)
            try:
                copied = signal_nightly.copy_tables_for_dbt(
                    spark,
                    _run_date(dag_run, data_interval_end),
                    namespace=ICEBERG_NAMESPACE,
                    input_dir=work_dir / "input",
                    run_time=sample_flow.run_end(data_interval_end, dag_run.run_after),
                )
            finally:
                spark.stop()
            run_dbt(
                dbt_bin=Path(os.environ["SIGNAL_DBT_BIN"]),
                project_dir=Path(os.environ["SIGNAL_DBT_PROJECT_DIR"]),
                input_dir=work_dir / "input",
                output_dir=MARTS_DIR,
                work_dir=work_dir / "work",
                loaded_at_utc=datetime.now(UTC),
            )
        return copied

    @task
    def publish_marts(dag_run=None, data_interval_end: datetime | None = None) -> dict:  # noqa: ANN001
        """Gate the marts, publish them, and copy them to where the API reads them (C9, C10)."""
        now_utc = datetime.now(UTC)
        summary = trail_publish.publish_marts(MARTS_DIR, TRAIL_PUBLISHED_DIR, now_utc)
        run_end = sample_flow.run_end(data_interval_end, dag_run.run_after)
        trail_publish.emit_publish_metric(summary, run_end, now_utc, METRICS_DIR)
        trail_publish.upload_published(
            aws_client("s3"),
            os.environ["PLATFORM_SITE_BUCKET"],
            os.environ["PLATFORM_LAKE_BUCKET"],
            TRAIL_PUBLISHED_DIR,
            METRICS_DIR,
        )
        return summary

    @task
    def copy_reports(dag_run=None, data_interval_end: datetime | None = None) -> dict:  # noqa: ANN001
        """Copy the hiker reports to the lake, mark them to expire, and count them (C23)."""
        spark = build_spark_session("signal_copy_reports", WAREHOUSE, use_glue=USE_GLUE)
        try:
            return signal_nightly.copy_reports(
                spark,
                aws_client("dynamodb"),
                f"portfolio-{os.environ['PLATFORM_ENV']}-signal-reports",
                _run_date(dag_run, data_interval_end),
                contracts_dir=_contracts_dir(),
                namespace=ICEBERG_NAMESPACE,
                run_time=sample_flow.run_end(data_interval_end, dag_run.run_after),
            )
        finally:
            spark.stop()

    @task
    def load_ookla(dag_run=None, data_interval_end: datetime | None = None) -> dict:  # noqa: ANN001
        """Load Ookla's newest quarter of Arizona speed-test tiles, once per quarter (C13)."""
        s3 = aws_client("s3")
        raw_bucket = os.environ["PLATFORM_RAW_BUCKET"]
        run_date = _run_date(dag_run, data_interval_end)
        quarter = signal_nightly.ookla_quarter_to_load(s3, raw_bucket, run_date)
        if quarter is None:
            return {"changed": False}
        spark = build_spark_session("signal_load_ookla", WAREHOUSE, use_glue=USE_GLUE)
        try:
            # The worldwide file (about 190 MB) is needed only while the step runs.
            with tempfile.TemporaryDirectory(prefix="ookla-") as work_dir:
                return signal_nightly.load_ookla_quarter(
                    spark,
                    s3,
                    raw_bucket,
                    quarter,
                    run_date,
                    contracts_dir=_contracts_dir(),
                    namespace=ICEBERG_NAMESPACE,
                    now_utc=datetime.now(UTC),
                    work_dir=Path(work_dir),
                )
        finally:
            spark.stop()

    @task
    def load_towers(dag_run=None, data_interval_end: datetime | None = None) -> dict:  # noqa: ANN001
        """Load the kept OpenCelliD cells for Arizona when the kept files change (C13)."""
        s3 = aws_client("s3")
        raw_bucket = os.environ["PLATFORM_RAW_BUCKET"]
        manifests = signal_nightly.tower_files_to_load(s3, raw_bucket)
        if manifests is None:
            return {"changed": False}
        spark = build_spark_session("signal_load_towers", WAREHOUSE, use_glue=USE_GLUE)
        try:
            return signal_nightly.load_towers(
                spark,
                s3,
                raw_bucket,
                manifests,
                _run_date(dag_run, data_interval_end),
                contracts_dir=_contracts_dir(),
                namespace=ICEBERG_NAMESPACE,
                now_utc=datetime.now(UTC),
            )
        finally:
            spark.stop()

    @task
    def publish_orbit_updates(dag_run=None, data_interval_end: datetime | None = None) -> dict:  # noqa: ANN001
        """Publish the run date's new element sets to Kafka (C14)."""
        spark = build_spark_session("signal_publish_orbit_updates", WAREHOUSE, use_glue=USE_GLUE)
        try:
            return signal_nightly.publish_orbit_updates(
                spark,
                _run_date(dag_run, data_interval_end),
                contracts_dir=_contracts_dir(),
                namespace=ICEBERG_NAMESPACE,
                bootstrap=orbit_stream.kafka_bootstrap(os.environ),
            )
        finally:
            spark.stop()

    @task
    def find_changed_satellites(dag_run=None, data_interval_end: datetime | None = None) -> dict:  # noqa: ANN001
        """Read the new element sets from Kafka and write orbit_changed_satellite (C14)."""
        spark = build_spark_session("signal_find_changed_satellites", WAREHOUSE, use_glue=USE_GLUE)
        try:
            return signal_nightly.find_changed_satellites(
                spark,
                _run_date(dag_run, data_interval_end),
                sample_flow.run_end(data_interval_end, dag_run.run_after),
                contracts_dir=_contracts_dir(),
                namespace=ICEBERG_NAMESPACE,
                bootstrap=orbit_stream.kafka_bootstrap(os.environ),
                checkpoint=orbit_stream.checkpoint_location(
                    os.environ["PLATFORM_LAKE_BUCKET"], os.environ["PLATFORM_ENV"]
                ),
            )
        finally:
            spark.stop()

    @task
    def refresh_snowflake() -> dict:
        """Refresh Snowflake's LAKE tables and check their counts against the lake (C15)."""
        return snowflake_refresh.run_refresh(
            os.environ["PLATFORM_ENV"],
            connect=snowflake_refresh.connect_with_key,
            ssm=aws_client("ssm"),
            glue=aws_client("glue"),
            s3=aws_client("s3"),
        )

    manifest = pull_orbits()
    checked = check_orbit_schema(manifest)
    loaded = load_orbits(manifest)
    checked >> loaded
    selected = select_dtc(manifest)
    loaded >> selected
    horizons = compute_horizons()
    trails = load_trails()
    coverage = load_coverage()
    reports = copy_reports()
    trails >> [horizons, coverage, reports]
    windows = compute_windows()
    [selected, horizons] >> windows
    published = [windows, coverage, reports] >> build_marts() >> publish_marts()
    loaded_quarterly = [load_ookla(), load_towers()]
    published >> loaded_quarterly
    changed = published >> publish_orbit_updates() >> find_changed_satellites()
    [changed, *loaded_quarterly] >> refresh_snowflake()


signal_phase_a_nightly()
