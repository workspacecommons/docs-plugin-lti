<h1 align="center">Docs LTI</h1>

<p align="center">
  Open your Docs documents from any learning platform, with LTI 1.3.
</p>

<p align="center">
  <a href="https://github.com/workspacecommons/docs-plugin-lti/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/workspacecommons/docs-plugin-lti/actions/workflows/ci.yml/badge.svg"></a>
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/license-MIT-blue.svg"></a>
</p>

> **⚠️ Draft: build on this at your own risk.** The plugin system of Docs is
> experimental: its API can change or disappear in any release of Docs, with
> no deprecation period, and every Docs upgrade can break a plugin. Read the
> [risks](https://github.com/workspacecommons/docs/blob/lti/v1/documentation/third-party-apps.md)
> before you start, pin the version of Docs you build against and expect to
> rework your plugin.

## What is Docs LTI?

[Docs](https://github.com/suitenumerique/docs) is the collaborative editor
of La Suite. This plugin makes it an **LTI 1.3 tool**: a learning platform
(Moodle, Canvas, Brightspace, Stud.IP...) adds a Docs activity to a course,
and its users open the document from the course page.

- **No account to create, no second login**: the learning platform signs
  the user in, and Docs matches them to their Docs account or gives them an
  identity scoped to the course.
- **The role follows the course role**: instructors edit; learners edit a
  shared document or read a handout, depending on the activity.
- **Inside the course page**: the document shows in the learning platform
  when the browser allows it, in a new tab otherwise.
- **Deep linking**: instructors pick or create the document from the
  learning platform's activity form.

Without the plugin, Docs is unchanged: no tables, no routes, no imports.

It has two halves, released together from the same tag:

- **`backend/`**: the Django application, published to PyPI
  (`docs-plugin-lti`, module `lti`);
- **`frontend/`**: the pages of deep linking, activation, waiting and
  errors, published to npm (`@workspacecommons/docs-plugin-lti`).

## Install it in Docs

Build the Docs images with both packages, from a Docs checkout with the
plugin system:

```bash
docker build --target backend-production \
  --build-arg DOCS_BACKEND_PLUGINS="docs-plugin-lti==0.1.0" \
  -t impress:backend-lti .
docker build -f src/frontend/Dockerfile --target frontend-production \
  --build-arg DOCS_FRONTEND_PLUGINS="@workspacecommons/docs-plugin-lti@0.1.0" \
  -t impress:frontend-lti .
```

Deploy these images with the Docs Helm chart of the same Docs checkout
(`src/helm/impress`), giving the backend the LTI secrets:

```yaml
backend:
  envFrom:
    - secretRef:
        name: docs-lti   # keys: LTI_TOOL_PRIVATE_KEY, LTI_GHOST_SUB_SECRET, LTI_PLATFORMS
```

The frontend image does not start without `FRAME_ANCESTORS_URL`, which tells
it where to ask the backend who may frame a page. That chart and the docker
compose files of Docs set it; with any other deployment, set it on the
frontend yourself (see
[who may frame Docs](docs/configuration.md#who-may-frame-docs)).

Then [configure](docs/configuration.md) the platforms and
[register Docs](docs/lms-registration.md) in each of them.

## Local development

### Prerequisites

- Docker, with Docker Compose;
- GNU Make, Python 3 and OpenSSL;
- Node.js and Yarn, for the frontend and the end-to-end tests;
- a Docs checkout with the plugin system (the `lti/v1` branch of
  [workspacecommons/docs](https://github.com/workspacecommons/docs) today), next
  to this repository in `../docs` (set `DOCS_DIR` to use another path).

The plugin is never installed into the Docs checkout: the Make targets mount
it in the Docs containers, or build Docs images from its packages.

### Quickstart: Docs in a fake learning platform

The end-to-end stack runs Docs with the plugin behind a fake learning
platform. It is the fastest way to see the plugin work:

```bash
# Once: the Docs e2e images and database, the frontend packages and Chromium
make -C ../docs bootstrap-e2e
(cd ../docs/src/frontend && yarn install)
(cd ../docs/src/frontend/apps/e2e && yarn install-playwright chromium)

make e2e
```

`make e2e` builds the Docs images from this repository's packages, starts
the stack, runs the Playwright tests and leaves the stack running. Then
open:

- **http://localhost:8084**, the fake learning platform: each course lists
  its activities, with **Launch** (open Docs in a new tab), **View
  (embedded)** (Docs inside the course page) and **Configure (deep link)**
  (pick the document, as an instructor);
- **http://localhost:8085**, Docs, on the single origin the learning
  platform reaches it on.

For instance, open the `course-dl` course, use **Configure (deep link)** to
pick or create a document, then **View (embedded)** to open it inside the
course. The fake learning platform keeps its activities in memory: restart
its `fake-lms` service to reset them.

The screenshots of the run are in `e2e-screenshots/index.html`.

### Tests and linting

```bash
# Backend, in the app-dev container of the Docs checkout
make test-backend
make lint-backend

# Frontend, against the packages of the Docs checkout
(cd ../docs/src/frontend && yarn install)
frontend/scripts/link-docs.sh
cd frontend
yarn lint
yarn test
```

### Make targets

| Target | What it does |
| --- | --- |
| `make test-backend` | Run the backend tests in the Docs `app-dev` container |
| `make lint-backend` | Lint the backend with ruff and pylint, with the configuration of Docs |
| `make e2e` | Build the images, start the e2e stack and run the Playwright tests |
| `make docs-images` | Pack both halves and build `impress:backend-lti` and `impress:frontend-lti` |
| `make mutation` | Mutation-test the changed code, backend and frontend |

See [CONTRIBUTING.md](CONTRIBUTING.md) for the details and the release.

## Documentation

- [Usage](docs/usage.md): what instructors and learners see.
- [Configuration](docs/configuration.md): the `LTI_*` settings and platforms.
- [LMS registration](docs/lms-registration.md): Moodle, Canvas,
  Brightspace...
- [Troubleshooting](docs/troubleshooting.md) and
  [known limitations](docs/known-limitations.md).
- [Architecture](docs/architecture.md).

## Contributing

Issues and pull requests are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md).
Report security issues privately, as [SECURITY.md](SECURITY.md) explains.

## License

MIT — see [LICENSE](LICENSE).
