# docs-plugin-lti
#
# Backend targets run inside a Docs checkout's ``app-dev`` container to reuse
# Docs' settings, deps, linters and interpreter, without downloading anything.
#
# DOCS_DIR defaults to ``../docs``, the sibling LTI-capable Docs checkout.
#
# ============================================================================
# VARIABLES

# The Docs checkout to run backend tests/linters against; must be ``lti/v1``
# or later. The plugin is mounted, not installed, so ``THIRD_PARTY_APPS``
# tells Docs to install it. See CONTRIBUTING.md.
DOCS_DIR ?= ../docs

# Driven with Docs' compose file and project directory so its volumes/env-file
# wiring (``./src/backend:/app``, the venv at ``/app/.venv``) is picked up.
# The containers run as the current user, as with Docs' own Makefile: the
# storage service writes to the checkout's ``data/`` directory. Exported, so
# the scripts that run ``$(COMPOSE)`` get it too.
DOCKER_USER ?= $(shell id -u):$(shell id -g)
export DOCKER_USER
COMPOSE := docker compose -f $(DOCS_DIR)/compose.yml --project-directory $(DOCS_DIR)

# Mounts this repo's backend so ``import lti`` resolves via ``PYTHONPATH``
# without any network-touching install.
BACKEND_DIR := $(CURDIR)/backend
MOUNT_TARGET := /plugins/backend

# ``$(MOUNT_TARGET)`` (this repo's ``backend/``) goes *before* ``/app`` so
# ``import lti`` resolves the committed copy under test, not Docs' ``/app/lti``.
BACKEND_ENV := \
	-e DJANGO_SETTINGS_MODULE=impress.settings \
	-e DJANGO_CONFIGURATION=Test \
	-e THIRD_PARTY_APPS=lti \
	-e LTI_GHOST_SUB_SECRET=ThisIsAnExampleSecretForTestsOnly-not-a-real-one \
	-e LTI_TOOL_PRIVATE_KEY_FILE=/run/lti-test-key.pem \
	-e PYTHONPATH=$(MOUNT_TARGET):/app

# A throwaway signing key for the tests, never used outside them
TEST_KEY := $(CURDIR)/.data/lti-test-key.pem
BACKEND_VOLUME := -v $(BACKEND_DIR):$(MOUNT_TARGET):ro -v $(TEST_KEY):/run/lti-test-key.pem:ro

# Default workdir (Docs' ``/app``) shadows this repo's mounted ``lti`` (cwd
# ``''`` wins over PYTHONPATH); the override avoids an ImportPathMismatchError.
WORKDIR_FLAG := --workdir $(MOUNT_TARGET)

# The packed packages served to the Docs image builds by ``make docs-images``.
# Already git-ignored, so it needs no ignore rule here.
DIST_DIR := $(CURDIR)/dist

# Port the image builds fetch the packages from; empty picks a free one.
DOCS_DIST_PORT ?=

# ============================================================================
# RULES

# Runs only ``lti/tests``, never the whole Docs suite. ``LTI_PLATFORMS`` is
# unset because Docs' ``env_file`` leaks the dev-only platform config.
$(TEST_KEY):
	@mkdir -p $(dir $@)
	@openssl genrsa -out $@ 2048 2>/dev/null
	@chmod 644 $@

# The part of Docs' bootstrap the backend targets need, so a fresh Docs
# checkout works: its network, local env files, media directory and signing
# key. Each step leaves what exists alone.
docs-setup: ## prepare the Docs checkout for the backend targets
	@$(MAKE) --no-print-directory -C $(DOCS_DIR) create-docker-network create-env-local-files data/media data/jwt/private.pem
.PHONY: docs-setup

# The services the backend tests use: the database and the media storage,
# with its buckets.
docs-services: docs-setup ## start the Docs services the backend tests need
	@$(COMPOSE) up -d --wait postgresql minio
	@$(COMPOSE) run --rm createbuckets
.PHONY: docs-services

test-backend: $(TEST_KEY) docs-services ## run the LTI backend test suite inside the Docs app-dev container
	$(COMPOSE) run --rm --no-deps \
		$(BACKEND_ENV) \
		$(BACKEND_VOLUME) \
		$(WORKDIR_FLAG) \
		app-dev sh -c 'unset LTI_PLATFORMS; exec pytest $(MOUNT_TARGET)/lti/tests'
.PHONY: test-backend

# Mutation-tests the files listed in ``FACTORY_MUTATION_FILES`` (one per
# line), the report going to ``FACTORY_MUTATION_REPORT``: the backend with mutmut in
# the Docs app-dev container (scripts/mutation.sh), the frontend with Stryker
# (scripts/mutation_front.sh).
mutation: $(TEST_KEY) ## mutation-test FACTORY_MUTATION_FILES, backend and frontend
	@bash scripts/mutation_all.sh
.PHONY: mutation

# The development server and the fake LMS are not application code.
MUTATION_EXCLUDE ?= ^backend/lti/(fake_lms/|factories\.py$$)

mutation-backend: $(TEST_KEY) ## mutation-test the backend files of FACTORY_MUTATION_FILES with mutmut
	@COMPOSE='$(COMPOSE)' \
	  BACKEND_ENV='$(BACKEND_ENV)' \
	  BACKEND_DIR='$(BACKEND_DIR)' \
	  TEST_KEY='$(TEST_KEY)' \
	  MUTATION_EXCLUDE='$(MUTATION_EXCLUDE)' \
	  bash scripts/mutation.sh
.PHONY: mutation-backend

mutation-frontend: ## mutation-test the frontend files of FACTORY_MUTATION_FILES with Stryker
	@bash scripts/mutation_front.sh
.PHONY: mutation-frontend

# Refreshes the French and German catalogs of the backend from its sources,
# then compiles them. Run from ``lti/``, where a ``locale`` folder exists:
# elsewhere ``makemessages`` would write to the LOCALE_PATHS of Docs. The
# ``.mo`` files are committed, Docs does not compile them (see pyproject.toml).
messages-backend: $(TEST_KEY) ## update and compile the translations of the LTI backend
	$(COMPOSE) run --rm --no-deps \
		$(BACKEND_ENV) \
		-v $(BACKEND_DIR):$(MOUNT_TARGET) -v $(TEST_KEY):/run/lti-test-key.pem:ro \
		--workdir $(MOUNT_TARGET)/lti \
		app-dev sh -c 'unset LTI_PLATFORMS; \
			python /app/manage.py makemessages -l fr -l de --no-obsolete --no-location \
				--ignore "tests/*" --ignore "fake_lms/*" --ignore "migrations/*" && \
			for lang in fr de; do \
				msgfmt --check --statistics -o locale/$$lang/LC_MESSAGES/django.mo \
					locale/$$lang/LC_MESSAGES/django.po || exit 1; \
			done'
.PHONY: messages-backend

# Lints ``backend/lti`` with ruff then pylint inside the Docs app-dev
# container, pointed at Docs' configs to reuse its ruleset (including ``S``).
#
# Ruff gets a ``src`` override so Docs' first-party modules aren't mis-sorted.
lint-backend: $(TEST_KEY) docs-setup ## lint the LTI backend with ruff and pylint inside the Docs app-dev container
	$(COMPOSE) run --rm --no-deps \
		$(BACKEND_ENV) \
		$(BACKEND_VOLUME) \
		$(WORKDIR_FLAG) \
		app-dev \
		sh -c 'ruff format --check --target-version py312 --cache-dir /tmp/ruff-cache --config /app/pyproject.toml $(MOUNT_TARGET)/lti && ruff check --target-version py312 --cache-dir /tmp/ruff-cache --config /app/pyproject.toml --config "src = [\"/app\", \"$(MOUNT_TARGET)\"]" $(MOUNT_TARGET)/lti && pylint --rcfile=/app/.pylintrc --reports=n $(MOUNT_TARGET)/lti'
.PHONY: lint-backend

E2E_SHOTS := $(CURDIR)/e2e-screenshots
DOCS_E2E_DIR := $(abspath $(DOCS_DIR))/src/frontend/apps/e2e
DOCS_NODE_MODULES := $(abspath $(DOCS_DIR))/src/frontend/node_modules
E2E_COMPOSE := PLUGIN_DIR=$(CURDIR) \
	docker compose --project-directory $(DOCS_DIR) \
	-f $(DOCS_DIR)/compose.yml -f $(DOCS_DIR)/compose-e2e.yml -f $(CURDIR)/e2e/compose-e2e.lti.yml

e2e: $(TEST_KEY) docs-images ## run the end-to-end tests against the e2e backend/frontend images
	@printf '{"extends":"%s/tsconfig.json","compilerOptions":{"baseUrl":".","paths":{"@playwright/test":["%s/@playwright/test"],"docs-e2e/*":["%s/__tests__/app-impress/*"]}}}\n' $(DOCS_E2E_DIR) $(DOCS_NODE_MODULES) $(DOCS_E2E_DIR) > e2e/tsconfig.json
	@$(E2E_COMPOSE) up -d --build --force-recreate --renew-anon-volumes app-dev yhub-e2e frontend-lti lti-proxy fake-lms
	@$(E2E_COMPOSE) up -d --no-recreate nginx frontend keycloak y-provider-converter docspec celery-dev
	@$(E2E_COMPOSE) exec -T app-dev sh -c 'python manage.py migrate --no-input && python manage.py flush --no-input && python manage.py create_demo'
	@rm -rf $(E2E_SHOTS) && mkdir -p $(E2E_SHOTS)
	@cd $(DOCS_E2E_DIR) && DOCS_E2E_DIR=$(DOCS_E2E_DIR) LTI_E2E_SHOTS_DIR=$(E2E_SHOTS) yarn playwright test --config $(CURDIR)/e2e/playwright.config.ts --project=chromium; \
		status=$$?; python3 $(CURDIR)/scripts/e2e-gallery.py $(E2E_SHOTS); \
		echo "Screenshots: $(E2E_SHOTS)/index.html"; exit $$status
.PHONY: e2e

# Builds Docs' ``impress:frontend-lti`` / ``impress:backend-lti`` images from
# this repo's packages. See scripts/build-docs-images.sh.
docs-images: ## pack this repo's packages and build the Docs images from them
	@DOCS_DIR='$(DOCS_DIR)' \
	  COMPOSE='$(COMPOSE)' \
	  BACKEND_DIR='$(BACKEND_DIR)' \
	  MOUNT_TARGET='$(MOUNT_TARGET)' \
	  DIST_DIR='$(DIST_DIR)' \
	  DOCS_DIST_PORT='$(DOCS_DIST_PORT)' \
	  bash scripts/build-docs-images.sh
.PHONY: docs-images
