"""Tests for the Spark jars baked into the Airflow image (spark-jars.txt and Dockerfile.airflow).

The nightly run must not depend on Maven Central, so the image holds every jar Spark needs
(Iceberg, Kafka, S3 through Hadoop). Spark loads each jar in PySpark's jars folder at start. Each
jar is pinned by version and by SHA-1, and the build fails on a mismatch.
"""

import re
from pathlib import Path

from sample_iceberg_job import ICEBERG_AWS_PACKAGE, ICEBERG_PACKAGE

BOX = Path(__file__).resolve().parent.parent
JAR_LIST = BOX / "spark-jars.txt"
DOCKERFILE = BOX / "Dockerfile.airflow"
SMOKE_TEST = BOX / "smoke_test_airflow_image.sh"
FETCH = BOX / "fetch_spark_jars.sh"
REQUIREMENTS = BOX / "requirements-airflow.txt"
PYPROJECT = BOX.parent.parent / "pyproject.toml"


def _jars() -> list[tuple[str, str]]:
    """Return (repository path, SHA-1) for each jar in the list."""
    lines = JAR_LIST.read_text(encoding="utf-8").splitlines()
    entries = [line.split() for line in lines if line.strip() and not line.startswith("#")]
    return [(path, sha1) for path, sha1 in entries]


def _names() -> list[str]:
    return [path.rsplit("/", 1)[1] for path, _ in _jars()]


def _image_pyspark_version() -> str:
    """Return the PySpark version the image installs, from requirements-airflow.txt."""
    pins = re.findall(r"^pyspark==(\S+)$", REQUIREMENTS.read_text(encoding="utf-8"), re.MULTILINE)
    assert len(pins) == 1
    return pins[0]


def test_every_jar_has_a_maven_path_with_its_version_and_a_40_digit_sha1():
    assert len(_jars()) == 8
    for path, sha1 in _jars():
        *group, artifact, version, file_name = path.split("/")
        assert group and file_name == f"{artifact}-{version}.jar", path
        assert re.fullmatch(r"[0-9a-f]{40}", sha1), path


def test_the_jars_are_the_ones_the_image_pyspark_and_the_iceberg_packages_need():
    """Spark's Kafka connector must be the same version as Spark itself."""
    names = _names()
    pyspark = _image_pyspark_version()

    assert f"spark-sql-kafka-0-10_2.12-{pyspark}.jar" in names
    assert f"spark-token-provider-kafka-0-10_2.12-{pyspark}.jar" in names
    assert "kafka-clients-3.4.1.jar" in names
    assert "commons-pool2-2.11.1.jar" in names
    assert "hadoop-aws-3.3.4.jar" in names
    assert "aws-java-sdk-bundle-1.12.262.jar" in names
    for package in (ICEBERG_PACKAGE, ICEBERG_AWS_PACKAGE):
        _, artifact, version = package.split(":")
        assert f"{artifact}-{version}.jar" in names


def test_the_image_takes_the_jars_from_the_build_folder_and_checks_their_sha1():
    """The build never contacts Maven Central; fetch_spark_jars.sh fills the folder first."""
    text = DOCKERFILE.read_text(encoding="utf-8")

    assert "spark-jars.txt" in text
    assert "repo1.maven.org" not in text
    assert "sha1sum --check" in text


def test_the_jars_are_stored_in_the_image_once():
    """A COPY of the jar folder is a layer of its own (about 364 MB) that a later rm cannot shrink.

    The build reads the folder through a bind mount instead, so only the step that puts the jars
    in PySpark's folder stores them.
    """
    text = DOCKERFILE.read_text(encoding="utf-8")

    assert "RUN --mount=type=bind,source=platform/box/spark-jars,target=/tmp/spark-jars" in text
    assert not re.search(r"^(COPY|ADD)\b.*platform/box/spark-jars/", text, re.MULTILINE)


def test_ci_spark_tests_install_the_same_pyspark_as_the_image():
    """The spark extra in pyproject.toml is what CI's Spark tests run on."""
    text = PYPROJECT.read_text(encoding="utf-8")

    assert f'spark = ["pyspark=={_image_pyspark_version()}"]' in text


def test_the_jar_folder_is_kept_out_of_git_but_not_out_of_the_build():
    root = BOX.parent.parent
    ignored = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "platform/box/spark-jars/" in ignored
    assert "spark-jars" not in (root / ".dockerignore").read_text(encoding="utf-8")


def _fake_curl(folder: Path, body: bytes) -> Path:
    """A curl stand-in that records its arguments and writes ``body`` to its --output path."""
    log = folder / "curl-args.txt"
    script = folder / "curl"
    script.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{log.as_posix()}"\n'
        "while [ $# -gt 0 ]; do\n"
        '  if [ "$1" = "--output" ]; then out="$2"; shift; fi\n'
        "  shift\n"
        "done\n"
        f"printf '%s' '{body.decode()}' > \"$out\"\n",
        encoding="utf-8",
        newline="\n",
    )
    script.chmod(0o755)
    return log


def _run_fetch(tmp_path: Path, jar_list: Path, curl_body: bytes):
    import os
    import shutil
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = _fake_curl(bin_dir, curl_body)
    out = tmp_path / "jars"
    env = dict(os.environ, PATH=f"{bin_dir.as_posix()}{os.pathsep}{os.environ['PATH']}")
    bash = shutil.which("bash")
    assert bash, "bash is needed for the fetch script tests"
    result = subprocess.run(
        [bash, FETCH.as_posix(), out.as_posix(), jar_list.as_posix()],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return result, out, log


GOOD = b"jar bytes"


def _list(tmp_path: Path, sha1: str) -> Path:
    path = tmp_path / "spark-jars.txt"
    path.write_text(f"# comment\norg/x/demo/1.0/demo-1.0.jar {sha1}\n", encoding="utf-8")
    return path


def _sha1(data: bytes) -> str:
    import hashlib

    return hashlib.sha1(data).hexdigest()  # noqa: S324, the list pins SHA-1 as Maven publishes it


def test_fetch_downloads_a_missing_jar_from_maven_with_retries_and_keeps_it(tmp_path):
    result, out, log = _run_fetch(tmp_path, _list(tmp_path, _sha1(GOOD)), GOOD)

    assert result.returncode == 0, result.stderr
    assert (out / "demo-1.0.jar").read_bytes() == GOOD
    args = log.read_text(encoding="utf-8")
    assert "https://repo1.maven.org/maven2/org/x/demo/1.0/demo-1.0.jar" in args
    assert "--retry" in args
    assert "--retry-all-errors" in args


def test_fetch_skips_a_jar_already_there_with_the_right_sha1(tmp_path):
    out = tmp_path / "jars"
    out.mkdir()
    (out / "demo-1.0.jar").write_bytes(GOOD)

    result, _, log = _run_fetch(tmp_path, _list(tmp_path, _sha1(GOOD)), b"other")

    assert result.returncode == 0, result.stderr
    assert not log.exists()
    assert (out / "demo-1.0.jar").read_bytes() == GOOD


def test_fetch_fails_and_keeps_nothing_when_the_download_has_the_wrong_sha1(tmp_path):
    result, out, log = _run_fetch(tmp_path, _list(tmp_path, _sha1(GOOD)), b"tampered")

    assert log.exists(), "the script must have tried the download"
    assert result.returncode != 0
    assert not (out / "demo-1.0.jar").exists()


def test_the_jars_go_in_the_folder_the_derby_removal_uses_after_that_removal():
    text = DOCKERFILE.read_text(encoding="utf-8")

    removal = text.index("derby-*.jar")
    jars = text.index("spark-jars.txt", removal)
    assert jars > removal
    assert text.count('os.path.join(os.path.dirname(pyspark.__file__), "jars")') == 2


def test_the_image_tells_spark_the_jars_are_already_there():
    assert "ENV SPARK_JARS_IN_IMAGE=1" in DOCKERFILE.read_text(encoding="utf-8")


def test_the_smoke_test_checks_every_jar_is_in_the_image():
    text = SMOKE_TEST.read_text(encoding="utf-8")

    assert "spark-jars.txt" in text
    assert "pyspark.__file__" in text
