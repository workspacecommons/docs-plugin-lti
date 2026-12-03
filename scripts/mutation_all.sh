#!/usr/bin/env bash
#
# Mutation-test the backend and the frontend files of FACTORY_MUTATION_FILES
# and write one report to FACTORY_MUTATION_REPORT.

set -euo pipefail

REPORT="${FACTORY_MUTATION_REPORT:?FACTORY_MUTATION_REPORT must be set}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

FACTORY_MUTATION_REPORT="$tmp/backend.json" make --no-print-directory mutation-backend
FACTORY_MUTATION_REPORT="$tmp/frontend.json" make --no-print-directory mutation-frontend
python3 scripts/mutation_merge.py "$tmp/backend.json" "$tmp/frontend.json" >"$REPORT"
