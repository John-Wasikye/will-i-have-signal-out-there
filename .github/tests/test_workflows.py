"""Rules for the GitHub workflows that reach AWS (design doc section 7.1).

The workflows cannot run on my machine, so these tests read the YAML and check the rules that
keep AWS safe: who can use which role, what waits for approval, and the order of the steps.
actionlint, in CI, checks that the files are valid workflows.
"""

import re
from pathlib import Path

import pytest
import yaml

GITHUB = Path(__file__).resolve().parent.parent
WORKFLOWS = GITHUB / "workflows"
ACTIONS = GITHUB / "actions"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _triggers(workflow: dict) -> dict:
    # YAML 1.1 reads the key `on` as True.
    return workflow.get("on", workflow.get(True))


def _runs(job_or_action: dict) -> str:
    return "\n".join(step.get("run", "") for step in job_or_action.get("steps", []))


def _uses(job_or_action: dict) -> list[str]:
    return [step["uses"] for step in job_or_action.get("steps", []) if "uses" in step]


@pytest.fixture(scope="module")
def terraform():
    return _load(WORKFLOWS / "terraform.yml")


@pytest.fixture(scope="module")
def terraform_apply():
    return _load(WORKFLOWS / "terraform-apply.yml")


@pytest.fixture(scope="module")
def deploy():
    return _load(WORKFLOWS / "deploy.yml")


@pytest.fixture(scope="module")
def deploy_environment():
    return _load(WORKFLOWS / "deploy-environment.yml")


@pytest.fixture(scope="module")
def terraform_init():
    return _load(ACTIONS / "terraform-init" / "action.yml")


# --- Every workflow -------------------------------------------------------------------------


def _all_workflows():
    return sorted(WORKFLOWS.glob("*.yml"))


@pytest.mark.parametrize("path", _all_workflows(), ids=lambda p: p.name)
def test_every_workflow_starts_with_read_only_permissions(path):
    assert _load(path).get("permissions") == {"contents": "read"}


@pytest.mark.parametrize("path", _all_workflows(), ids=lambda p: p.name)
def test_no_workflow_runs_pull_requests_with_the_repository_secrets(path):
    assert "pull_request_target" not in _triggers(_load(path))


@pytest.mark.parametrize(
    "path", [*_all_workflows(), *sorted(ACTIONS.glob("*/action.yml"))], ids=lambda p: p.name
)
def test_every_outside_action_is_pinned_to_a_full_commit_sha(path):
    # A tag such as v7 can be moved to other code by whoever controls the action's repository.
    # A full commit SHA cannot. The comment names the version so Dependabot and a reader can
    # tell what the SHA is.
    text = path.read_text(encoding="utf-8")
    for line in text.splitlines():
        if "uses:" in line and "./" not in line:
            reference = line.split("uses:")[1].strip()
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", reference), line


# --- Terraform: plan on pull requests, apply after approval ---------------------------------


def test_terraform_runs_on_pull_requests_and_on_merges_to_main(terraform):
    triggers = _triggers(terraform)
    assert triggers["pull_request"]["branches"] == ["main"]
    assert triggers["push"]["branches"] == ["main"]


def test_the_plan_runs_for_both_environments_on_pull_requests_only(terraform):
    plan = terraform["jobs"]["plan"]
    assert "github.event_name == 'pull_request'" in plan["if"]
    assert {entry["env"] for entry in plan["strategy"]["matrix"]["include"]} == {"dev", "live"}


def test_the_plan_skips_pull_requests_from_forks(terraform):
    assert "head.repo.full_name == github.repository" in terraform["jobs"]["plan"]["if"]


def test_the_plan_uses_the_plan_role_and_writes_nothing(terraform):
    plan = terraform["jobs"]["plan"]
    text = yaml.safe_dump(plan)
    assert "TF_PLAN_ROLE_ARN_" in text
    assert "TF_APPLY_ROLE_ARN" not in text
    assert "-lock=false" in _runs(plan)
    assert "terraform apply" not in _runs(plan)
    assert "environment" not in plan


def test_the_plan_checks_that_every_listed_parameter_exists(terraform):
    plan = terraform["jobs"]["plan"]
    check = next(step for step in plan["steps"] if "parameter_paths.py" in step.get("run", ""))
    assert '--check-aws --env "${ENV}"' in check["run"]
    assert check["env"]["ENV"] == "${{ matrix.env }}"


def test_dev_is_applied_first_and_live_only_after_dev(terraform):
    jobs = terraform["jobs"]
    assert jobs["apply-dev"]["with"]["env"] == "dev"
    assert jobs["apply-live"]["with"]["env"] == "live"
    assert jobs["apply-live"]["needs"] == "apply-dev"
    for name in ("apply-dev", "apply-live"):
        assert jobs[name]["uses"] == "./.github/workflows/terraform-apply.yml"
        assert "github.event_name == 'push'" in jobs[name]["if"]


def test_the_apply_waits_for_the_github_environment_and_uses_its_role(terraform_apply):
    job = terraform_apply["jobs"]["apply"]
    assert job["environment"] == "${{ inputs.env }}"
    assert "secrets.TF_APPLY_ROLE_ARN" in yaml.safe_dump(job)
    assert job["permissions"] == {"contents": "read", "id-token": "write"}


def test_the_apply_runs_exactly_the_plan_it_made(terraform_apply):
    runs = _runs(terraform_apply["jobs"]["apply"])
    assert "terraform plan" in runs and "-out=tfplan" in runs
    assert "terraform apply" in runs and "tfplan" in runs.split("terraform apply")[1]
    assert runs.index("terraform plan") < runs.index("terraform apply")


def test_two_applies_never_run_at_the_same_time(terraform):
    concurrency = terraform["concurrency"]
    assert concurrency["cancel-in-progress"] is False
    assert "apply" in concurrency["group"]


@pytest.mark.parametrize("job", ["plan", "apply-dev", "apply-live"])
def test_terraform_jobs_skip_until_aws_is_set_up(terraform, job):
    assert "vars.AWS_SET_UP == 'true'" in terraform["jobs"][job]["if"]


def test_alert_addresses_come_from_secrets_not_variables(terraform, terraform_apply):
    for document in (terraform, terraform_apply):
        text = yaml.safe_dump(document)
        assert "secrets[format('ALERT_EMAILS_" in text
        assert "vars[format('ALERT_EMAILS_" not in text


def _step_running(job: dict, command: str) -> dict:
    return next(step for step in job["steps"] if command in step.get("run", ""))


def test_the_live_plan_signs_in_to_snowflake_with_the_read_only_key(terraform):
    step = _step_running(terraform["jobs"]["plan"], "terraform plan")
    assert "/portfolio/live/signal/snowflake-terraform-plan-key" in step["run"]
    assert "snowflake-terraform-apply-key" not in yaml.safe_dump(terraform)
    assert step["env"]["SNOWFLAKE_USER"] == "SIGNAL_TERRAFORM_PLAN"
    assert step["env"]["SNOWFLAKE_ROLE"] == "SIGNAL_TERRAFORM_PLAN"
    assert '"${ENV}" = live' in step["run"]


def test_the_live_apply_signs_in_to_snowflake_with_the_apply_key(terraform_apply):
    step = _step_running(terraform_apply["jobs"]["apply"], "terraform apply")
    assert "/portfolio/live/signal/snowflake-terraform-apply-key" in step["run"]
    assert step["env"]["SNOWFLAKE_USER"] == "SIGNAL_TERRAFORM_APPLY"
    assert step["env"]["SNOWFLAKE_ROLE"] == "SIGNAL_TERRAFORM_APPLY"
    assert '"${ENV}" = live' in step["run"]


@pytest.mark.parametrize(
    ("fixture", "job", "command"),
    [("terraform", "plan", "terraform plan"), ("terraform_apply", "apply", "terraform apply")],
)
def test_the_snowflake_key_stays_inside_its_step_and_is_masked(request, fixture, job, command):
    step = _step_running(request.getfixturevalue(fixture)["jobs"][job], command)
    assert "::add-mask::" in step["run"]
    assert "export SNOWFLAKE_PRIVATE_KEY=" in step["run"]
    assert "GITHUB_ENV" not in step["run"]
    assert "GITHUB_OUTPUT" not in step["run"]
    assert step["env"]["SNOWFLAKE_AUTHENTICATOR"] == "SNOWFLAKE_JWT"


@pytest.mark.parametrize(
    ("fixture", "job", "command"),
    [("terraform", "plan", "terraform plan"), ("terraform_apply", "apply", "terraform apply")],
)
def test_snowflake_account_names_come_from_secrets(request, fixture, job, command):
    env = _step_running(request.getfixturevalue(fixture)["jobs"][job], command)["env"]
    assert env["SNOWFLAKE_ORGANIZATION_NAME"] == "${{ secrets.SNOWFLAKE_ORGANIZATION_NAME }}"
    assert env["SNOWFLAKE_ACCOUNT_NAME"] == "${{ secrets.SNOWFLAKE_ACCOUNT_NAME }}"
    assert env["TF_VAR_snowflake_iam_user_arn"] == "${{ secrets.SNOWFLAKE_IAM_USER_ARN }}"


def test_init_reads_the_state_for_the_right_environment(terraform_init):
    runs = _runs(terraform_init["runs"])
    assert "key=${ENV}/terraform.tfstate" in runs
    assert "terraform init" in runs
    assert "build_package.py" in runs


# --- Deploy: dev, then live -----------------------------------------------------------------


def test_deploy_runs_on_merges_to_main_or_when_i_start_it(deploy):
    # A deploy I start from another branch builds the image, but the dev and live
    # environments accept only main, so nothing reaches AWS.
    assert set(_triggers(deploy)) == {"push", "workflow_dispatch"}
    assert _triggers(deploy)["push"]["branches"] == ["main"]


def test_the_deploy_jobs_pass_the_secrets_on(deploy):
    for name in ("dev", "live"):
        assert deploy["jobs"][name]["secrets"] == "inherit"


def test_the_image_is_built_on_arm_and_scanned_before_any_deploy(deploy):
    image = deploy["jobs"]["image"]
    assert image["runs-on"] == "ubuntu-24.04-arm"
    names = [step.get("name", "") for step in image["steps"]]
    scan = next(i for i, name in enumerate(names) if "Scan" in name)
    upload = next(
        i for i, step in enumerate(image["steps"]) if "upload-artifact" in step.get("uses", "")
    )
    assert scan < upload
    assert "vars.AWS_SET_UP == 'true'" in image["if"]


CACHE_ACTION = "actions/cache@55cc8345863c7cc4c66a329aec7e433d2d1c52a9"


@pytest.mark.parametrize("which", ["ci", "deploy"])
def test_the_image_build_takes_the_spark_jars_from_the_cache_then_the_fetch_script(deploy, which):
    """Maven Central answered 429 to a CI build on Dec 6, 2026; the build no longer asks it."""
    ci = _load(WORKFLOWS / "ci.yml")
    job = {"ci": ci["jobs"]["box-image"], "deploy": deploy["jobs"]["image"]}[which]
    steps = job["steps"]
    cache = next(
        (i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/cache@")), None
    )
    fetch = next(
        (i for i, s in enumerate(steps) if "fetch_spark_jars.sh" in s.get("run", "")), None
    )
    build = next(i for i, s in enumerate(steps) if "docker build" in s.get("run", ""))

    assert cache is not None and fetch is not None
    assert steps[cache]["uses"] == CACHE_ACTION
    assert steps[cache]["with"]["path"] == "platform/box/spark-jars"
    assert "hashFiles('platform/box/spark-jars.txt')" in steps[cache]["with"]["key"]
    assert cache < fetch < build
    assert "platform/box/spark-jars" in steps[fetch]["run"]


def test_the_spark_tests_use_the_image_jars_from_the_cache_not_a_download_at_test_time(deploy):
    """Spark's own download of Iceberg from Maven Central failed CI on Nov 13 and Dec 10, 2026.

    The Spark job takes the same 8 pinned jars as the image, from the same cache, puts them where
    the image puts them, and tells Spark not to download any.
    """
    ci = _load(WORKFLOWS / "ci.yml")
    steps = ci["jobs"]["spark"]["steps"]
    image_cache = next(
        s
        for s in ci["jobs"]["box-image"]["steps"]
        if s.get("uses", "").startswith("actions/cache@")
    )
    cache = next(
        (i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/cache@")), None
    )
    fetch = next(
        (i for i, s in enumerate(steps) if "fetch_spark_jars.sh" in s.get("run", "")), None
    )
    copy = next((i for i, s in enumerate(steps) if "pyspark.__file__" in s.get("run", "")), None)
    tests = next(i for i, s in enumerate(steps) if "pytest" in s.get("run", ""))

    assert cache is not None and fetch is not None and copy is not None
    assert steps[cache]["uses"] == CACHE_ACTION
    assert steps[cache]["with"] == image_cache["with"]
    assert cache < fetch < copy < tests
    assert "platform/box/spark-jars" in steps[fetch]["run"]
    assert "platform/box/spark-jars" in steps[copy]["run"]
    assert str(steps[tests].get("env", {}).get("SPARK_JARS_IN_IMAGE")) == "1"


def test_dev_is_deployed_first_and_live_only_after_dev(deploy):
    jobs = deploy["jobs"]
    assert jobs["dev"]["needs"] == "image"
    assert jobs["live"]["needs"] == "dev"
    assert jobs["dev"]["with"]["env"] == "dev"
    assert jobs["live"]["with"]["env"] == "live"


def test_the_deploy_waits_for_the_github_environment_and_uses_its_role(deploy_environment):
    job = deploy_environment["jobs"]["deploy"]
    assert job["environment"] == "${{ inputs.env }}"
    assert "secrets.DEPLOY_ROLE_ARN" in yaml.safe_dump(job)


def test_the_site_upload_leaves_the_box_files_alone(deploy_environment):
    runs = _runs(deploy_environment["jobs"]["deploy"])
    sync = next(line for line in runs.splitlines() if "aws s3 sync" in line)
    assert "--delete" in sync
    assert '--exclude "published/*"' in sync
    assert '--exclude "status.json"' in sync


def test_the_image_is_tagged_with_the_commit(deploy_environment):
    runs = _runs(deploy_environment["jobs"]["deploy"])
    assert "docker push" in runs
    assert "${GITHUB_SHA}" in runs


# --- CI -------------------------------------------------------------------------------------


def test_the_site_job_lints_and_audits_its_packages():
    site = _load(WORKFLOWS / "ci.yml")["jobs"]["site"]
    runs = _runs(site)
    assert "npm run lint" in runs
    # Trivy skips development packages, so npm audit is what covers the build tools.
    assert "npm audit" in runs


def test_the_site_audit_goes_through_the_gate_with_dated_exceptions():
    """npm audit cannot skip one advisory, so its report goes to the gate before lint runs."""
    steps = _load(WORKFLOWS / "ci.yml")["jobs"]["site"]["steps"]
    runs = [step.get("run", "") for step in steps]
    (audit,) = [run for run in runs if "npm audit --json" in run]
    assert "npm audit --json" in audit
    assert "npm_audit_gate.py" in audit
    assert "npm-audit-exceptions.txt" in audit
    assert runs.index(audit) < runs.index("npm run lint")


@pytest.mark.parametrize(
    ("workflow", "job"), [("ci.yml", "site"), ("deploy-environment.yml", "deploy")]
)
def test_the_site_packages_are_checked_against_their_registry_signatures(workflow, job):
    """Right after the install, before any package code runs in a build, lint or test step."""
    steps = _load(WORKFLOWS / workflow)["jobs"][job]["steps"]
    lines = [line.strip() for step in steps for line in step.get("run", "").splitlines()]
    install = lines.index("npm ci")
    assert lines[install + 1] == "npm audit signatures"


def test_the_python_job_checks_the_formatting_too():
    runs = _runs(_load(WORKFLOWS / "ci.yml")["jobs"]["python"])
    assert "ruff check ." in runs
    assert "ruff format --check ." in runs


def test_the_terraform_job_runs_tflint_with_the_repository_settings():
    runs = _runs(_load(WORKFLOWS / "ci.yml")["jobs"]["terraform"])
    assert "tflint" in runs
    assert "platform/terraform/.tflint.hcl" in runs
    assert (GITHUB.parent / "platform" / "terraform" / ".tflint.hcl").is_file()


def test_a_rerun_deploy_skips_an_image_that_is_already_pushed(deploy_environment):
    # The repository refuses to overwrite a tag, so a second push of the same commit fails.
    runs = _runs(deploy_environment["jobs"]["deploy"])
    assert "aws ecr describe-images" in runs
    assert runs.index("aws ecr describe-images") < runs.index("docker push")


# --- The account number stays out of the public logs ----------------------------------------
#
# The repository is public, so anyone can read the workflow logs and job summaries. GitHub hides
# a secret's value wherever it appears in a log, but prints a variable as it is. Every value that
# holds the AWS account number is therefore a secret, and so is the account number itself, so it
# is also hidden inside longer text such as the ARNs in a Terraform plan.

ACCOUNT_VALUES = [
    "TF_STATE_BUCKET",
    "TF_STATE_KMS_KEY_ARN",
    "TF_PLAN_ROLE_ARN_",
    "TF_APPLY_ROLE_ARN",
    "DEPLOY_ROLE_ARN",
    "SITE_BUCKET",
    "AIRFLOW_REPOSITORY",
]


@pytest.mark.parametrize(
    "path", [*_all_workflows(), *sorted(ACTIONS.glob("*/action.yml"))], ids=lambda p: p.name
)
def test_values_that_hold_the_account_number_come_from_secrets(path):
    text = path.read_text(encoding="utf-8")
    for name in ACCOUNT_VALUES:
        assert f"vars.{name}" not in text, name
        assert f"vars[format('{name}" not in text, name


def _aws_jobs():
    for path in _all_workflows():
        for name, job in (_load(path).get("jobs") or {}).items():
            if any("configure-aws-credentials" in uses for uses in _uses(job)):
                yield pytest.param(job, id=f"{path.name}:{name}")


@pytest.mark.parametrize("job", list(_aws_jobs()))
def test_every_aws_sign_in_hides_the_account_number(job):
    sign_in = next(
        step for step in job["steps"] if "configure-aws-credentials" in step.get("uses", "")
    )
    assert sign_in["with"]["mask-aws-account-id"] is True
    assert job["env"]["AWS_ACCOUNT_ID"] == "${{ secrets.AWS_ACCOUNT_ID }}"


def test_there_are_aws_jobs_to_check():
    assert len(list(_aws_jobs())) == 3


def test_the_plan_summary_hides_the_account_number(terraform):
    # Hiding secrets is a log feature, so the plan text is masked before it reaches the summary.
    plan = terraform["jobs"]["plan"]
    step = next(step for step in plan["steps"] if "GITHUB_STEP_SUMMARY" in step.get("run", ""))
    summary = step["run"].split("GITHUB_STEP_SUMMARY")[0]
    assert 'sed "s/${AWS_ACCOUNT_ID}/***/g" plan.txt' in summary
    assert "cat plan.txt" not in summary


def test_the_api_tests_run_on_the_exact_versions_the_package_ships():
    # pyproject.toml allows ranges, so without this the tests would run on the newest releases
    # while Lambda runs the locked ones.
    steps = _load(WORKFLOWS / "ci.yml")["jobs"]["python"]["steps"]
    runs = [step.get("run", "") for step in steps]
    install = next(i for i, run in enumerate(runs) if 'pip install -e ".[dev]"' in run)
    lock = next(i for i, run in enumerate(runs) if "requirements-lock.txt" in run)
    test = next(i for i, run in enumerate(runs) if run.strip() == "pytest")
    assert install < lock < test
    assert "--no-deps" in runs[lock] and "--require-hashes" in runs[lock]


def test_the_dbt_environment_is_checked_against_each_package_s_stated_limits():
    # dbt installs with --no-deps, which skips every version check. pip check reads each
    # package's stated limits, so a version dbt does not support fails CI instead of passing.
    runs = _runs(_load(WORKFLOWS / "ci.yml")["jobs"]["python"])
    install = runs.index("-r platform/box/requirements-dbt.txt")
    check = runs.index(".venv-dbt/bin/python -m pip check")
    assert install < check
