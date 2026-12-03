#!/bin/sh
#
# Transpile src/ into dist/ as ES modules.
#
# Docs does not compile its plugins: the package must ship JavaScript. Nothing
# is bundled, so `react`, `react/jsx-runtime`, `@docs/plugin-sdk` and the other
# peer dependencies stay imports and resolve to the copies Docs builds with.
# esbuild only strips the types and turns JSX into calls (no type-check, `lint`
# does that); it is run through npx at a pinned version so that `npm pack` needs
# no prior `npm install`. Runs as the `prepack` script.

set -eu

cd "$(dirname "$0")/.."

rm -rf dist

# Every source file except the tests, which stay out of the package (paths
# have no spaces, so the list can be split by the shell).
files=$(
  find src \( -name '*.ts' -o -name '*.tsx' \) \
    ! -path '*/__tests__/*' ! -name '*.spec.*' ! -name '*.test.*' | sort
)

# shellcheck disable=SC2086
npx --yes esbuild@0.25.10 $files \
  --outdir=dist --outbase=src --format=esm --target=es2022 \
  --jsx=automatic --sourcemap

# The types Docs reads when it type-checks the registry of its plugins.
cp types/index.d.ts dist/index.d.ts
