"""The packages the box's own scripts (the database backup and the watchdog) install on the host.

These scripts run with the box's AWS role, outside the Airflow image. Each package they need,
dependencies included, is pinned to an exact version with the SHA-256 of its file, and the
install refuses anything else (pip's --require-hashes). Without that, every install took the
newest botocore boto3 allowed: on Dec 10, 2026 one published 36 minutes earlier.
"""

import re
from pathlib import Path

BOX = Path(__file__).resolve().parent.parent
HOST_REQUIREMENTS = BOX / "requirements-host.txt"
INSTALL = BOX / "install.sh"
# What boto3 and pyarrow need on Python 3.11, from their package metadata.
EVERY_HOST_PACKAGE = {
    "boto3",
    "botocore",
    "s3transfer",
    "jmespath",
    "python-dateutil",
    "six",
    "urllib3",
    "pyarrow",
}


def _requirements() -> dict[str, list[str]]:
    """Return each pinned package's 'name==version' line with the hashes that follow it."""
    text = HOST_REQUIREMENTS.read_text(encoding="utf-8").replace("\\\n", " ")
    lines = [line.split("#", 1)[0].strip() for line in text.splitlines()]
    entries = {}
    for line in filter(None, lines):
        spec, *options = line.split()
        entries[spec] = options
    return entries


def test_every_host_package_is_pinned_with_the_sha256_of_its_file():
    entries = _requirements()

    assert entries
    for spec, options in entries.items():
        assert re.fullmatch(r"[a-z0-9.\-]+==[0-9][0-9a-z.]*", spec), spec
        hashes = [option for option in options if option.startswith("--hash=")]
        assert hashes, f"{spec} has no --hash"
        assert all(re.fullmatch(r"--hash=sha256:[0-9a-f]{64}", item) for item in hashes), spec


def test_the_pins_cover_every_package_boto3_and_pyarrow_need():
    names = {spec.split("==")[0] for spec in _requirements()}

    assert names == EVERY_HOST_PACKAGE


def test_the_install_refuses_a_file_whose_hash_is_not_listed():
    lines = INSTALL.read_text(encoding="utf-8").splitlines()
    pip_line = next(line for line in lines if "requirements-host.txt" in line)

    assert "--require-hashes" in pip_line


def test_the_install_never_builds_a_host_package_from_source():
    lines = INSTALL.read_text(encoding="utf-8").splitlines()
    pip_line = next(line for line in lines if "requirements-host.txt" in line)

    assert "--only-binary=:all:" in pip_line
