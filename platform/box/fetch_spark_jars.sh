#!/usr/bin/env bash
# Put every jar in spark-jars.txt into a folder, checked against its SHA-1, for the Airflow image
# build (Dockerfile.airflow copies the folder in and checks each jar again).
#
#   bash platform/box/fetch_spark_jars.sh platform/box/spark-jars [jar list]
#
# A jar already in the folder with the right SHA-1 is kept, so a folder restored from the CI cache
# needs no download. A missing jar comes from Maven Central, with retries, because Maven Central
# answers 429 (too many requests) to busy shared addresses such as GitHub's runners. A download
# with the wrong SHA-1 is deleted and the script fails.
set -euo pipefail

folder="${1:?usage: fetch_spark_jars.sh <folder> [jar list]}"
jar_list="${2:-$(dirname "${BASH_SOURCE[0]}")/spark-jars.txt}"
mkdir -p "${folder}"

while read -r path sha1; do
  jar="${folder}/${path##*/}"
  if [ -f "${jar}" ] && echo "${sha1}  ${jar}" | sha1sum --check --status -; then
    echo "kept ${path##*/}"
    continue
  fi
  curl --fail --silent --show-error --location \
    --retry 5 --retry-all-errors --retry-delay 10 --retry-max-time 300 \
    --output "${jar}" "https://repo1.maven.org/maven2/${path}"
  if ! echo "${sha1}  ${jar}" | sha1sum --check --status -; then
    rm -f "${jar}"
    echo "SHA-1 mismatch for ${path}" >&2
    exit 1
  fi
  echo "fetched ${path##*/}"
done < <(grep --invert-match '^#' "${jar_list}" | grep --invert-match '^[[:space:]]*$')
