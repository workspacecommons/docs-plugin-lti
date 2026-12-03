#!/usr/bin/env bash
#
# Point the frontend tooling at a Docs checkout: verify it, link this
# repo's frontend/node_modules to the hoisted node_modules of its frontend
# workspace, then print how to install Docs and run this repo's lint/test.
#
# The plugin installs no package of its own: with the link, yarn finds the
# tools (tsc, eslint, vitest) and Node, TypeScript and Vite resolve Docs'
# packages from this repository. Nothing is written into the Docs checkout.
# The link is git-ignored, and replaced when run again; a real node_modules
# directory is never touched.
#
# Usage: frontend/scripts/link-docs.sh [DOCS_DIR]
#   DOCS_DIR defaults to ../../docs (a sibling checkout of this repository).

set -euo pipefail

# This repository's root (two levels up from scripts/ inside frontend/).
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# Resolve DOCS_DIR: first argument overrides, else the DOCS_DIR environment
# variable, else the sibling checkout default.
DOCS_DIR="${1:-${DOCS_DIR:-../../docs}}"
DOCS_DIR="$(cd "${DOCS_DIR}" && pwd)"

FRONTEND_DIR="${DOCS_DIR}/src/frontend"
PLUGIN_FRONTEND_DIR="${REPO_DIR}/frontend"

warn() {
  printf '%s\n' "$*" >&2
}

# Verify DOCS_DIR is a Docs checkout.
if [[ ! -f "${FRONTEND_DIR}/package.json" ]]; then
  warn "error: DOCS_DIR does not point at a Docs checkout."
  warn "  DOCS_DIR=${DOCS_DIR}"
  warn "  expected to find ${FRONTEND_DIR}/package.json"
  warn "Pass the path to a Docs checkout, e.g.:"
  warn "  frontend/scripts/link-docs.sh /path/to/docs"
  warn "See CONTRIBUTING.md for how the plugin resolves Docs."
  exit 1
fi

# Link node_modules; Docs' may not be installed yet, the link then waits for it.
link="${PLUGIN_FRONTEND_DIR}/node_modules"
if [[ -e "${link}" && ! -L "${link}" ]]; then
  warn "error: ${link} is a directory, not a link to the Docs checkout."
  warn "Remove it to let the plugin use the packages of Docs."
  exit 1
fi
ln -sfn "${FRONTEND_DIR}/node_modules" "${link}"
printf 'Linked %s\n  to %s\n' "${link}" "${FRONTEND_DIR}/node_modules"

# Tell the user what to do next; do not run yarn install ourselves.
printf '\n'
printf 'Install Docs so its tooling (eslint, vitest) is available:\n'
printf '  (cd %s && yarn install)\n' "${FRONTEND_DIR}"
printf '\n'
printf 'Then lint and test the plugin from this repository:\n'
printf '  (cd %s && yarn lint && yarn test)\n' "${PLUGIN_FRONTEND_DIR}"
