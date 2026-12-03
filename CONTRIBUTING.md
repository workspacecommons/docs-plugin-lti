# Developing the plugin

The plugin imports from Docs, so developing and testing it needs a Docs
checkout with the plugin system (the `lti/v1` branch of
[workspacecommons/docs](https://github.com/workspacecommons/docs) today),
`../docs` by default (set `DOCS_DIR` to use another one).

## Frontend

The plugin installs no package of its own: `frontend/scripts/link-docs.sh`
links `frontend/node_modules` to the `node_modules` of the Docs checkout
(git-ignored, nothing is written into Docs), where the lint and test tooling
finds its tools and Docs' packages.

```bash
(cd "$DOCS_DIR/src/frontend" && yarn install)
frontend/scripts/link-docs.sh
cd frontend
yarn lint    # tsc --noEmit + eslint
yarn test    # vitest
```

`yarn lint` regenerates the git-ignored `tsconfig.docs.json` that resolves
`@docs/plugin-sdk` in the Docs checkout. `npm run extract-translations`
refreshes the keys of every `locales/<lang>.json` file.

## Backend

The tests run in the `app-dev` container of the Docs checkout, with
`backend/` mounted on its `PYTHONPATH`, and only run the tests of this
plugin. The lint uses the configuration of Docs.

```bash
make test-backend
make lint-backend
```

The fake learning platform (`lti.fake_lms`) is a development and e2e helper,
excluded from the published package.

The backend strings (the admin, the API messages) are translated in
`backend/lti/locale/<lang>/LC_MESSAGES/django.po`. After changing a string,
`make messages-backend` updates the catalogs and compiles them: translate the
new entries, run it again, and commit both the `.po` and the `.mo` files. Docs
does not compile the catalogs of its plugins, so the package ships them
compiled. A test fails when a catalog has an untranslated entry or a `.mo`
file is out of date.

`make mutation` checks that the tests notice a small change in the code
modified since `HEAD` ([mutmut](https://github.com/boxed/mutmut) for the
backend, [Stryker](https://stryker-mutator.io) for the frontend, installed
apart with `npm install --prefix .data/stryker @stryker-mutator/core
@stryker-mutator/vitest-runner`). `MUTATION_SCOPE=all` mutates whole files
and `MUTATION_JOBS` sets the number of changes tested at once; `make
mutation-backend` and `make mutation-frontend` run one side only.

## End-to-end tests

The Playwright tests (`e2e/specs/lti.spec.ts`) drive launches, the embedded
document and deep linking from the fake learning platform:

```bash
make -C ../docs bootstrap-e2e
make e2e
```

`make e2e` builds the Docs images with this repository's packages (`make
docs-images`), starts `e2e/compose-e2e.lti.yml` on top of the Docs e2e stack
(the fake learning platform on `localhost:8084`, Docs on `localhost:8085`)
and runs the tests.

## Images from an unpublished plugin

`make docs-images` packs both halves into `dist/`, serves them on a local
port and builds `impress:frontend-lti` and `impress:backend-lti` from the
Docs checkout with them.

## Release

The two halves share one version: `frontend/package.json` and
`backend/pyproject.toml`.

1. Bump both versions to the same value.
2. Tag and push: `git tag vX.Y.Z && git push origin vX.Y.Z`.
3. The `release` workflow runs the checks, verifies the tag matches both
   versions, then publishes to npm and PyPI with trusted publishing (OIDC,
   no stored credentials).

The npm package and the PyPI project must first be configured for trusted
publishing from this repository.
