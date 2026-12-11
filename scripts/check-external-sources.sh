#!/usr/bin/env bash
# Fail if a task or template of a role hardcodes an external host. Every external
# source must be a variable in the role defaults, so that a site without internet
# access can point it at a mirror (see docs/pages/airgap.md).
set -euo pipefail

cd "$(dirname "$0")/.."

hosts='ghcr\.io|quay\.io|docker\.io|gcr\.io|registry\.k8s\.io|pkg\.dev|github\.com|githubusercontent|amazonaws'
url='(https?|oci)://[a-z0-9.-]+\.[a-z]{2,}([/:"'"'"' ]|$)'

# The registry hosts that name an upstream of a mirror are not sources. Only these fields
# are removed, a URL on the same line is still checked.
found="$(grep -rnEi "${url}|${hosts}" roles/*/tasks roles/*/templates \
  | sed -E "s/'host': '[^']*'//g; s/server = \"[^\"]*\"//g" \
  | grep -Ei "${url}|${hosts}" || true)"

if [ -n "${found}" ]; then
  echo "Hardcoded external hosts, move them to the role defaults:" >&2
  echo "${found}" >&2
  exit 1
fi
