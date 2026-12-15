# Changelog: Platform

## Dec 15, 2026: CI's Spark tests use the image's jars

- Two Spark test files start Spark the way the pipelines do, and outside the image that made Spark download the Iceberg jar from Maven Central at test time, with no retry; it failed the job on Nov 13 and Dec 10, 2026. The Spark job now restores the 8 pinned jars from the same cache as the image build (fetching any missing one with retries and a SHA-1 check), copies them into PySpark's jars folder and sets `SPARK_JARS_IN_IMAGE=1`, as the image does. The tests now run on the exact jars the box runs.

## Dec 14, 2026: dev has no session box

- The `session_box` module has a new `enabled` setting (default on). Off creates nothing: no instance, security group, schedules or idle alarm. Dev sets it off: nothing was ever installed on the dev box, and a stopped box still pays for its 50 GB disk, about $4 a month, plus $0.10 for its alarm.
- Making the resources optional added an index to their addresses, so `moved` blocks map each old address to the new one. Live keeps its box with no change.
- The cost tables said the disk was billed "while running" at $0.55; a stopped box keeps its disk, so the live box's disk is $4.00 a month.

## Dec 14, 2026: site and box packages, and npm hardening

- Dependabot's site group (#109: react-router-dom, vite, @vitejs/plugin-react, vitest, eslint, typescript-eslint, globals, @types/react) and box group (#117: idna, opentelemetry-api, python-slugify in the dbt environment; boto3 and botocore 1.44.20 on the host) come in unchanged, in one pull request with one Deploy and one reinstall. Every new version was published at least 7 days before. The site lock changes 46 entries; none has an install script. The five without provenance (eslint, @types/react, ignore, globals, source-map-js) were checked by hand: their npm commit matches the GitHub tag, apart from @types/react, which DefinitelyTyped publishes without tags.
- Dependabot listed the source archive's hash beside the wheel's for boto3 and botocore. I kept the wheel hashes only, and the host install now also passes `--only-binary=:all:`, so pip never builds a host package from source.
- `app/.npmrc` turns install scripts off (`ignore-scripts=true`); in Deploy, `npm ci` runs in a job that may ask AWS for a sign-in token. It also sets `min-release-age=7`, so a lock update takes only versions at least 7 days old.
- CI and Deploy run `npm audit signatures` right after `npm ci`, so a package whose registry signature or provenance does not verify stops the job before any of its code runs in a build, lint or test.
- Dependabot waits 7 days after a release before proposing it (`cooldown`), for Actions, the box's pip packages and the site's npm packages.

## Dec 10, 2026: the box's own packages are pinned with checksums

- The database backup and the watchdog run on the box with its AWS role, outside the Airflow image. Their requirements pinned only boto3 and pyarrow, so every install took the newest dependencies boto3 allowed. On Dec 10 the reinstall took botocore 1.44.23, published 36 minutes earlier. I replaced it on the box with 1.44.16 (checked by its SHA-256) and restarted the watchdog.
- `requirements-host.txt` now lists all eight packages (boto3, botocore, s3transfer, jmespath, python-dateutil, six, urllib3, pyarrow) at exact versions with the SHA-256 of each file, and `install.sh` installs them with `--require-hashes`, so pip refuses any other version or file.

## Dec 10, 2026: box packages, with Spark 3.5.10 and its Kafka connector

- Dependabot's box group (11 updates, each published at least 7 days before) moves pyspark from 3.5.9 to 3.5.10, among others. Spark's Kafka connector must match Spark's version, but the jar test pinned "3.5.9" itself, so CI passed with the old connector jars.
- The two connector jars in `spark-jars.txt` move to 3.5.10 (SHA-1s from Maven Central's `.sha1` files), and the `spark` extra in `pyproject.toml`, which CI's Spark tests install, moves to 3.5.10 too. Spark 3.5.10 still uses Hadoop 3.3.4, Kafka clients 3.4.1 and commons-pool2 2.11.1, so the other jars stay.
- The jar tests now read the version from `requirements-airflow.txt` and check `pyproject.toml`, so a future pyspark bump fails CI until the connector follows.

## Dec 10, 2026: minimatch 11.0.10, no audit exceptions left

- The minimatch override moves from 11.0.8 to 11.0.10 (Nov 30, published by GitHub Actions with provenance; its npm commit matches the GitHub tag v11.0.10). It fixes the low advisory GHSA-3924-r96c-gp9w, so `npm audit` reports nothing.
- GitHub withdrew the picomatch advisory GHSA-fc5q-39xc-vjpf on Nov 18, 2026, and `npm audit` no longer reports it, so I removed its exception. The exception list is now empty.
- Checked before the commit: the lock file changes only minimatch; installed with `npm ci --ignore-scripts`; installed packages match the lock file; `npm audit signatures` verified 179 registry signatures and 78 attestations; lint still fails on a throwaway unused variable, so its file matching works.

## Dec 6, 2026: the image build no longer asks Maven Central each time

- A CI image build failed when Maven Central answered 429 (too many requests); the other CI run of the same commit passed. GitHub's runners share addresses, and each push built the image twice, each downloading all eight Spark jars.
- `platform/box/fetch_spark_jars.sh` fills `platform/box/spark-jars/` from `spark-jars.txt`: it keeps a jar whose SHA-1 matches and downloads the rest with retries. CI and Deploy restore that folder from GitHub's cache (`actions/cache` v6.1.0, pinned by commit), keyed on the jar list, before the build.
- `Dockerfile.airflow` copies the jars from the build folder and checks each SHA-1 again; it no longer downloads anything from Maven Central. The other steps, Debian's security updates included, still run fresh on every build. The jars in the image are the same files.
- Dec 10, 2026: the first image built this way (e0b5c7e) was 1,937,608,854 bytes instead of about 1,573,000,000, because the `COPY` of the jar folder made a layer of its own (about 364 MB) next to the layer that puts the jars in PySpark's folder. The build now reads the folder through a BuildKit bind mount, so the jars are stored once.

## Dec 4, 2026: site lint packages: minimatch 11.0.8, a dated wait for cross-spawn

- New advisories (Dec 1 to 4) for minimatch 11.0.4 and cross-spawn 7.0.6 failed the site job's audit. Both are lint-only packages.
- The minimatch override moves to 11.0.8 (Nov 11, published with provenance), which fixes all three minimatch advisories. I chose it over the newest 11.0.10 (Nov 30) to keep a 7-day wait on new versions, because hijacked releases are usually caught within days.
- cross-spawn's fix, 7.1.0, was published Nov 28, inside that wait, so its two advisories are accepted until Dec 6, 2026. The flaws are Windows-only, and CI runs on Linux.
- Dec 6, 2026: the wait ended, so cross-spawn moves 7.0.6 to 7.1.2 (Nov 29; 7.1.1 and 7.1.2 finish the same Windows fix) and its exception lines are removed. Installed with `npm ci --ignore-scripts`; `npm audit signatures` verified 179 registry signatures and 78 attestations. A low advisory, GHSA-3924-r96c-gp9w (minimatch 11.0.6 to 11.0.9, fixed in 11.0.10), remains; the gate blocks only moderate and above.
- Checked before the commit: the lock file changes only minimatch and `@isaacs/nonrecursive-glob-match` (1.0.3 to 1.1.0); installed with `npm ci --ignore-scripts`; `npm audit signatures` verified 179 registry signatures and 78 attestations.

## Dec 4, 2026: Spark checkpoints are kept

- ADR-0034: the lake's `spark-checkpoints` rule (delete after 7 days) is removed. It deleted part of the orbit stream's checkpoint from Nov 26, 2026, and `find_changed_satellites` failed every night from Nov 27 to Dec 4. Spark removes its own old batches, so the folder levels off at about 65 MB.
- Requirement PR-20, trip-planner FR-59 and ADR 0016, both operations tables and the storage module README follow. A Terraform test fails if a live lake rule expires the stream's checkpoint.

## Nov 17, 2026: the site's package audit accepts dated exceptions

- GitHub published advisory GHSA-fc5q-39xc-vjpf (picomatch, ReDoS, high) at 15:56 UTC. Every picomatch version up to the newest, 4.0.7, is affected and none is fixed, so `npm audit --audit-level=moderate` failed the site job on every branch.
- `npm audit` cannot skip one advisory, so the site job now saves its JSON report and `.github/scripts/npm_audit_gate.py` decides. It still fails on anything of moderate severity or worse, and on an audit that could not run, unless `.github/npm-audit-exceptions.txt` lists the advisory with an expiry date that has not passed, the same way `.trivyignore` works for the Airflow image.
- Accepted until Dec 17, 2026: GHSA-fc5q-39xc-vjpf. picomatch is a development package used only by the build, lint and test tools with my own file patterns; it is not in the site visitors load.

## Nov 13, 2026: the session box runs on demand

- ADR-0033: the session box (dev and live) runs on demand, not on spot. It replaces point 3 of ADR-0012 ("Spot only"). From Nov 10, 2026 AWS reclaimed the spot box or had no spot capacity on most nights, and its capacity score for `t4g.2xlarge` was 1 out of 10 in every us-east-1 zone.
- The design doc, requirements PR-08 and PR-30, the platform requirements, runbooks PRB-1 and PRB-3 and the cost table follow. The on-demand nightly cost cell said $2 to $3.35; 22 hours at $0.2688 is $5.91, so the planned on-demand AWS total is about $40.
- The watchdog keeps its spot notice check; on demand it never fires.

## Oct 28, 2026: incident records live in S3 and can be closed

- Each incident is filed in the lake as soon as it opens, numbered from what the lake already holds, and an upload never replaces a record the lake has (ADR-0024 update).
- A command closes a record with its cause and fix (operations, section 2).
- The nightly DAG allows one active run, and a fresh install starts it unpaused (pull request 14).
- A spot warning no longer records an incident. It sends the stop email, and the email plus the watchdog's log are the note that runbook PRB-3 asks for. Only the 2-hour maximum records an incident.
- The Airflow image installs Authlib 1.9.0 over the 1.8.0 that Airflow's constraint file pins. The image scan found CVE-2026-96760 (a signature check skipped in `deserialize_json`) and fails on any critical flaw that has a fix. The running boxes keep 1.8.0 until their next reinstall; their Airflow accepts no inbound traffic.

## Oct 22, 2026: Parameter Store check

- OQ-P10 answered: the Parameter Store path check is built with the platform skeleton. The paths are listed in `checks/parameter_paths.yaml`, CI checks them against the naming convention and the code, and the pull request plan checks that each listed parameter exists.

## Oct 9, 2026: defaults confirmed

- John confirmed ADR-0012 (10:00 UTC nightly start), ADR-0019 (30-day raw-file lock) and ADR-0032 (SHA-256 content hashes). Their status is now Accepted.

## Rev 2, Oct 9, 2026 (John's approvals)

- OQ-P01 approved: the SNS email and the Iceberg metrics table (ADR-0024), and SHA-256 for content hashes (ADR-0032). Both are now Accepted.
- OQ-P02 partly approved: the 4-hour session limit and the 2-hour nightly maximum are approved as written. The idle-alarm duration is still open, to be set from the first test run.

## Rev 1, Oct 9, 2026

Scope: shared by all five projects (Projects 1 to 5).

First full draft of the platform document set, written before any platform coding, as the Documentation Plan requires.

### Added

- README, requirements (skeleton steps 0.1 to 0.5, operations hardening 1B.9, the sixteen engineering standards, quality requirements and acceptance checks), and the 17-section design doc.
- Platform decision records 0001 to 0017, recorded from John's Oct 9 decisions in Build Plan Decisions. ADR-0024 (monitoring defaults) and ADR-0032 (SHA-256 hashes) are Defaults for John's approval.
- Shared contracts: platform_run_metrics, platform_incidents and status_json (ODCS v3.0.2).
- openapi-serving-template.yaml: the API spec each project copies (health and sample routes).

### Open for John

- OQ-P01: approve the defaults in ADR-0024 (SNS email, metrics table in the lake) and ADR-0032 (SHA-256).
- OQ-P02: approve the session limits and measure the idle-alarm duration.
- Spikes: OQ-P03 (ARM Marquez build), OQ-P04 (memory on the 32 GB box).
- Decisions: OQ-P05 to OQ-P10 (preview deploys, backups, Iceberg retention, freshness rule, API throttles, Parameter Store check).

### Not yet written (while building)

- Reference from code, operations and runbooks, security and privacy, licence register, and the platform model card (second round).

## Oct 9, 2026: decision records consolidated, references corrected, PDF built

- One set of 32 numbered decision records (0001 to 0032) is the set of record. The 17 older records were kept in `adrs/_superseded/` until Oct 9, 2026, when they were removed as duplicate old versions. Their content is covered by the numbered set.
- New records: 0031 (container images on ARM) and 0032 (SHA-256 for content hashes, a default).
- Corrected against the build plan and the Project 1 decisions: the assistant's monthly limit is $10 (Project 1 ADR 0038; the build plan's $15 is superseded); OQ-P numbers now match the design doc; references to other projects' records and to archived logs were removed; contract names now match the files.
- Citations in the design doc, requirements and this changelog were moved to the new record numbers.
- `contracts/usage_events.yaml` (the shared event format) is a draft for John's approval. The duplicate `metrics_table.yaml` was in `contracts/_superseded/` and was removed as an old version; `platform_run_metrics.yaml` is the metrics table.
- The platform PDF is built: `full-documentation.pdf` (71 pages). It was named `Platform - full documentation.pdf` until the PDFs were moved into each project's folder.
- Decided: `contracts/llm_calls.yaml` is the one call-log table for every project. It gains the X-Ray `trace_id`, and questions are stored only as a keyed HMAC. Project 1's older copy was in `Will I have signal out there/contracts/_superseded/` and was removed as an old version.
- Decided: the usage-event field list is accepted as drafted. The session gap is 30 minutes, and events are deleted after 90 days (ADR 0025).
