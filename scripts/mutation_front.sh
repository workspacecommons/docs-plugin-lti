#!/usr/bin/env bash
#
# Mutation-test the lines of the frontend a change touches with Stryker,
# running only the Vitest tests that cover each mutant.
#
# FACTORY_MUTATION_FILES lists the files (repo-relative, one per line) and the
# report goes to FACTORY_MUTATION_REPORT: see scripts/mutation_front_report.py.
# MUTATION_SCOPE=all mutates every line of the files instead of the changed
# ones (counted from MUTATION_BASE, HEAD by default), MUTATION_JOBS is the
# number of workers. The results are kept in
# frontend/.stryker, so that only what changed is tested again.

set -euo pipefail

REPORT="${FACTORY_MUTATION_REPORT:?FACTORY_MUTATION_REPORT must be set}"
JOBS="${MUTATION_JOBS:-4}"
STRYKER="${STRYKER_BIN:-$PWD/.data/stryker/node_modules/.bin/stryker}"

files="$(printf '%s\n' "${FACTORY_MUTATION_FILES:-}" |
  grep -E '^frontend/src/.*\.tsx?$' |
  grep -v -E '/__tests__/|\.(spec|test)\.tsx?$|\.d\.ts$|/styled\.ts$' || true)"

selectors=""
for file in $files; do
  path="${file#frontend/}"
  ranges=""
  if [ -z "${MUTATION_SCOPE:-}" ] && git ls-files --error-unmatch "$file" >/dev/null 2>&1; then
    ranges="$(git diff -U0 "${MUTATION_BASE:-HEAD}" -- "$file" |
      sed -n 's/^@@ -[0-9,]* +\([0-9]*\),\{0,1\}\([0-9]*\) @@.*/\1 \2/p' |
      while read -r start count; do
        count="${count:-1}"
        [ "$count" = "0" ] && continue
        printf '%s:%s-%s,' "$path" "$start" "$((start + count - 1))"
      done)"
    [ -z "$ranges" ] && continue
    selectors="$selectors${ranges}"
  else
    selectors="$selectors$path,"
  fi
done
selectors="${selectors%,}"

if [ -z "$selectors" ]; then
  echo '{"killed": 0, "survivors": []}' >"$REPORT"
  exit 0
fi

cd frontend
"$STRYKER" run -c stryker.config.json --concurrency "$JOBS" --mutate "$selectors" >&2
python3 ../scripts/mutation_front_report.py .stryker/report.json >"$REPORT"
