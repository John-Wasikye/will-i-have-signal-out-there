"""The site's npm settings (app/.npmrc), which every npm command in app/ reads.

Install scripts run with whatever the install can reach; in the Deploy job that includes the
right to ask AWS for a sign-in token. No package in the lock needs one on Linux or Windows.
The release-age setting keeps a lock update from taking a version younger than 7 days.
"""

from pathlib import Path

NPMRC = Path(__file__).resolve().parents[2] / "app" / ".npmrc"


def _settings() -> dict[str, str]:
    lines = [
        line.split("#", 1)[0].strip() for line in NPMRC.read_text(encoding="utf-8").splitlines()
    ]
    return dict(line.split("=", 1) for line in lines if line)


def test_packages_never_run_install_scripts():
    assert _settings()["ignore-scripts"] == "true"


def test_a_lock_update_takes_only_versions_at_least_7_days_old():
    assert _settings()["min-release-age"] == "7"
