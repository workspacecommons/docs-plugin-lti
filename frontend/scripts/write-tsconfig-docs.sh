#!/usr/bin/env bash
#
# Generate the git-ignored tsconfig.docs.json used by this repository's
# TypeScript tooling.
#
# The plugin's sources import from Docs' `@docs/plugin-sdk` aliases, and its
# `tsc --noEmit` type-check must run against Docs' TypeScript configuration,
# which defines those aliases. Unlike vitest.config.ts and eslint.config.mjs
# (plain JS/ESM modules), the TypeScript configuration cannot read
# `process.env.DOCS_DIR` at runtime, so the Docs-facing part of the config is
# materialised here into tsconfig.docs.json, derived from DOCS_DIR.
#
# tsconfig.json (committed) extends ./tsconfig.docs.json. Because the
# generated file contains the machine's own DOCS_DIR paths, it is never
# committed; regenerate it after moving DOCS_DIR or cloning on a new machine.
#
# Usage: frontend/scripts/write-tsconfig-docs.sh [DOCS_DIR]
#   DOCS_DIR defaults to ../../docs (a sibling checkout of this repository).

set -euo pipefail

# REPO_DIR is this repository's root (two levels up from scripts/ inside
# frontend/); the generated shim is written to frontend/tsconfig.docs.json.
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# Resolve DOCS_DIR: first argument overrides, else the DOCS_DIR environment
# variable, else the sibling checkout default.
DOCS_DIR="${1:-${DOCS_DIR:-../../docs}}"
DOCS_DIR="$(cd "${DOCS_DIR}" && pwd)"

IMPRESS_DIR="${DOCS_DIR}/src/frontend/apps/impress"
OUT_FILE="${REPO_DIR}/frontend/tsconfig.docs.json"

warn() {
  printf '%s\n' "$*" >&2
}

# 1. Verify DOCS_DIR is a Docs checkout with the expected impress config.
if [[ ! -f "${IMPRESS_DIR}/tsconfig.json" ]]; then
  warn "error: DOCS_DIR does not point at a Docs frontend checkout."
  warn "  DOCS_DIR=${DOCS_DIR}"
  warn "  expected to find ${IMPRESS_DIR}/tsconfig.json"
  warn "Point DOCS_DIR at a Docs checkout, e.g.:"
  warn "  frontend/scripts/write-tsconfig-docs.sh /path/to/docs"
  warn "See CONTRIBUTING.md for how the plugin resolves Docs."
  exit 1
fi

# 2. Write tsconfig.docs.json, holding every include: tsconfig.json cannot add
#    its own, they would replace these.
cat > "${OUT_FILE}" <<EOF
{
  "extends": "${IMPRESS_DIR}/tsconfig.json",
  "include": [
    "${IMPRESS_DIR}/src/custom-next.d.ts",
    "${IMPRESS_DIR}/vitest.setup.ts",
    "src/**/*.ts",
    "src/**/*.tsx",
    "types/**/*.ts",
    "vitest.config.ts"
  ]
}
EOF

printf 'Wrote %s\n' "${OUT_FILE}"
printf '  extends  %s\n' "${IMPRESS_DIR}/tsconfig.json"
