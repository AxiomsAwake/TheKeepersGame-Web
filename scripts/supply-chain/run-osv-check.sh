#!/bin/bash
set -euo pipefail
base=${1:?Supply the full base commit SHA}
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
scanner=$scratch/osv-scanner
curl --fail --silent --show-error --location --retry 2 \
  https://github.com/google/osv-scanner/releases/download/v2.7.1/osv-scanner_linux_amd64 \
  --output "$scanner"
printf '%s  %s\n' fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8 "$scanner" | sha256sum --check --status
chmod 700 "$scanner"
XDG_CACHE_HOME=$scratch/cache python3 -B scripts/supply-chain/osv_diff.py "$scanner" "$base"
