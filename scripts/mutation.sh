#!/usr/bin/env bash
#
# Mutation-test the functions a change touches with mutmut, in the Docs
# app-dev container, running only the tests that cover each mutant.
#
# FACTORY_MUTATION_FILES lists the files (repo-relative, one per line) and the
# report goes to FACTORY_MUTATION_REPORT: see scripts/mutation_report.py.
# MUTATION_SCOPE=all mutates every function of the files instead of the
# changed ones, MUTATION_BASE (default HEAD) is the revision the changes are
# counted from, MUTATION_JOBS is the number of mutants tested at once. The
# Python package under backend/ is MUTATION_PACKAGE (default lti),
# MUTATION_EXCLUDE a regex of the files left alone and MUTATION_DB_TEST a test
# file that creates the test database. The environment comes from the
# Makefile mutation-backend target.

set -euo pipefail

COMPOSE="${COMPOSE:?COMPOSE must be set to the docker compose command of the Docs checkout}"
BACKEND_ENV="${BACKEND_ENV:?}"
BACKEND_DIR="${BACKEND_DIR:?}"
TEST_KEY="${TEST_KEY:-}"
PKG="${MUTATION_PACKAGE:-lti}"
EXCLUDE="${MUTATION_EXCLUDE:-^$}"
DB_TEST="${MUTATION_DB_TEST:-$PKG/tests/test_models.py}"
REPORT="${FACTORY_MUTATION_REPORT:?FACTORY_MUTATION_REPORT must be set}"
JOBS="${MUTATION_JOBS:-3}"

# Kept between runs: the results of the mutants already tested, and mutmut's
# record of which tests cover which function, which takes a test run to build.
STATE="${MUTATION_STATE_DIR:-.data/mutation}"
mkdir -p "$STATE/work"

files="$(printf '%s\n' "${FACTORY_MUTATION_FILES:-}" |
  grep -E "^backend/$PKG/.*\.py\$" |
  grep -v -E "$EXCLUDE" || true)"
# shellcheck disable=SC2086
python3 scripts/mutation_scope.py changes $files >"$STATE/changes.json"

# Only the source files change between runs; the mutants of a function that
# did not change keep their result.
rm -rf "${STATE:?}/work/$PKG"
cp -r "$BACKEND_DIR/$PKG" "$STATE/work/$PKG"
find "$STATE/work/$PKG" -name __pycache__ -prune -exec rm -rf {} +
cp scripts/mutation_report.py scripts/mutation_scope.py "$STATE/"
cp scripts/mutation_conftest.py "$STATE/work/conftest.py"
{
  echo '[tool.mutmut]'
  printf 'source_paths = [%s]\n' "$(printf '%s\n' "$files" | sed -e 's#^backend/##' -e 's/.*/"&"/' | paste -sd, -)"
  echo "also_copy = [\"$PKG\", \"conftest.py\"]"
  echo 'pytest_add_cli_args = ["--reuse-db"]'
  echo "pytest_add_cli_args_test_selection = [\"$PKG/tests/\"]"
  echo "do_not_mutate = [\"$PKG/migrations/*\", \"$PKG/tests/*\"]"
} >"$STATE/work/pyproject.toml"

# The tests need Postgres and the object storage of Docs
$COMPOSE up -d postgresql minio createbuckets >&2

key_mount=()
if [ -n "$TEST_KEY" ]; then key_mount=(-v "$TEST_KEY:/run/lti-test-key.pem:ro"); fi

# shellcheck disable=SC2086
$COMPOSE run --rm --no-deps \
  $BACKEND_ENV \
  -e PYTHONPATH=/mutation/tools:/app \
  -e MUTATION_JOBS="$JOBS" \
  -e MUTATION_DB_TAG="$PKG" \
  -e DB_TEST="$DB_TEST" \
  -e SCOPE="${MUTATION_SCOPE:+--$MUTATION_SCOPE}" \
  -v "$PWD/$STATE:/mutation" \
  "${key_mount[@]}" \
  --workdir /mutation/work \
  app-dev sh -c '
    unset LTI_PLATFORMS
    [ -d /mutation/tools/mutmut ] || pip install --quiet --target /mutation/tools mutmut >&2
    # The databases are created one by one: creating them at once fails
    # on the template they are copied from.
    slot=0
    while [ "$slot" -lt "$MUTATION_JOBS" ]; do
      MUTATION_DB_SLOT=$slot python -m pytest -q --reuse-db -p no:cacheprovider \
        --import-mode=importlib "$DB_TEST" >&2
      slot=$((slot + 1))
    done
    python /mutation/mutation_scope.py select /mutation/changes.json $SCOPE >/mutation/selectors
    if [ ! -s /mutation/selectors ]; then echo "{\"killed\": 0, \"survivors\": []}" >/mutation/report.json; exit 0; fi
    # Tests may have changed since the survivors were tested
    survivors="$(python /mutation/mutation_report.py /mutation/selectors --survivors)"
    if [ -n "$survivors" ]; then
      python -m mutmut run --max-children "$MUTATION_JOBS" $survivors >&2
    fi
    python -m mutmut run --max-children "$MUTATION_JOBS" $(cat /mutation/selectors) >&2
    python /mutation/mutation_report.py /mutation/selectors >/mutation/report.json
  '
cp "$STATE/report.json" "$REPORT"
