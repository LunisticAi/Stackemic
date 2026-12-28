.DEFAULT_GOAL := help

UV ?= uv

TYPESCRIPT_DIR := packages/clients/typescript
WEBMCP_TYPESCRIPT_DIR := packages/adapters/webmcp/client/typescript
TANSTACK_TYPESCRIPT_DIR := packages/clients/plugins/tanstack
DEVTOOLS_DIR := packages/apps/devtools
VSCODE_DIR := packages/apps/vscode
PROJECT ?= $(CURDIR)
VSCODE_VSIX := $(VSCODE_DIR)/dist/stackemic-vscode.vsix
RELEASE_IMAGE ?= stackemic-production-baseline:local
PREPROD_DIST_DIR ?= dist/preprod-mcp
PREPROD_RUNTIME_CONSTRAINTS := $(PREPROD_DIST_DIR)/runtime-constraints.txt
PREPROD_MCP_CLI ?= $(shell $(UV) tool dir --bin 2>/dev/null)/stackemic-mcp
PREPROD_MCP_TOOL_PYTHON ?= $(shell $(UV) tool dir 2>/dev/null)/stackemic-mcp/bin/python
PREPROD_PACKAGE_DIRS := \
	packages/stackemic \
	packages/adapters/fastmcp \
	packages/adapters/fastmcp/relay \
	packages/tooling/mcp-server
PREPROD_LOCAL_PACKAGES := stackemic-core stackemic-fastmcp stackemic-fastmcp-relay stackemic-mcp
PREPROD_NO_EMIT_FLAGS := $(foreach package,$(PREPROD_LOCAL_PACKAGES),--no-emit-package $(package))
ifndef RELEASE_COMPOSE_PROJECT
RELEASE_COMPOSE_PROJECT = stackemic-release-check-$(shell $(UV) run python -c "import uuid; print(uuid.uuid4().hex[:12])")
endif
GIT_COMMON_DIR := $(shell git rev-parse --path-format=absolute --git-common-dir)
CODE ?= code

ifeq ($(OS),Windows_NT)
PY_ENV ?=
else
PY_ENV ?= PYTHONPATH=$(CURDIR)
endif
PYTHON ?= $(PY_ENV) $(UV) run python
PYTEST ?= $(PY_ENV) $(UV) run python -m pytest

WINDOWS_MAINTAINED_TESTS := \
	packages/stackemic/tests/unit/test_cache_paths.py \
	packages/stackemic/tests/unit/test_runtime_registry.py \
	packages/stackemic/tests/e2e/test_windows_default_cache_vite.py \
	packages/stackemic/tests/unit/test_application_runtime_coordination.py \
	packages/stackemic/tests/unit/test_application_runtime_hardening.py \
	packages/stackemic/tests/unit/test_cli_command_launcher.py \
	packages/adapters/cli/tests/test_cli_launcher.py \
	packages/stackemic/tests/integration/test_migration_contract.py \
	packages/stackemic/tests/integration/test_application_runtime_singleton.py::test_installed_singleton_cli_help_uses_configured_name_not_python_c \
	packages/stackemic/tests/integration/test_application_runtime_singleton.py::test_runtime_cli_reports_and_stops_exact_installed_application \
	packages/adapters/fastmcp/tests \
	packages/stackemic/tests/integration/test_installed_mcp_private_bridge.py::test_installed_subprocess_sqlite_write_session_state_and_result_completion \
	packages/stackemic/tests/integration/test_fastmcp_request_context_transport.py::test_real_streamable_http_transport_uses_fallback_but_roots_override_it \
	packages/tooling/language-server/tests/test_lsp_protocol.py::test_file_uri_paths_preserve_windows_drives_and_unc_hosts \
	packages/stackemic/tests/unit/test_node_toolchain_contract.py::test_typescript_install_make_target_runs_with_native_windows_make

ifeq ($(OS),Windows_NT)
MAINTAINED_PYTEST_ARGS := $(WINDOWS_MAINTAINED_TESTS)
else
MAINTAINED_PYTEST_ARGS := -m "not benchmark and not e2e"
endif

.PHONY: test ensure-python-test-env test-all test-unit test-integration test-e2e test-webmcp-e2e test-webmcp-native-e2e test-network-e2e test-network-distant test-network-internet test-node-toolchain test-benchmarks format format-check typecheck typecheck-operations preprod-build preprod-install preprod-verify preprod-info release-sync release-check release-static release-python release-packages release-typescript release-devtools release-vscode release-container release-security docs-check docsdoc-bootstrap docsdoc-check docsdoc-sync help gen-endpoints dev devtools devtools-build devtools-preview vscode ensure-typescript-install ensure-typescript-build ensure-devtools-install ensure-vscode-install bootstrap-clean

help:
	@echo "Available targets:"
	@echo "  make test             # Run maintained tests for the current platform"
	@echo "  make test-all         # Run maintained suites, including prepared E2E"
	@echo "  make test-unit        # Run unit tests (excluding integration)"
	@echo "  make test-integration  # Run integration tests only"
	@echo "  make test-e2e         # Build TypeScript and run Python E2E tests"
	@echo "  make test-webmcp-e2e  # Run WebMCP browser E2E tests with Playwright"
	@echo "  make test-webmcp-native-e2e # Run WebMCP E2E tests with native Google Chrome"
	@echo "  make test-network-e2e # Run node network E2E tests on Docker"
	@echo "  make test-network-distant # Run the node network test with a distant machine"
	@echo "  make test-network-internet # Run node network E2E tests through a public relay"
	@echo "  make test-node-toolchain # Run cross-platform Node/npm toolchain checker tests"
	@echo "  make test-benchmarks  # Run reviewed Python benchmark thresholds"
	@echo "  make format           # Format and sort Python imports with Ruff"
	@echo "  make format-check     # Check Ruff format, imports, and complexity budgets"
	@echo "  make typecheck        # Type-check core and flat extension packages"
	@echo "  make typecheck-operations # Type-check maintained release and deployment Python"
	@echo "  make preprod-install  # Build and install stackemic-mcp from this checkout"
	@echo "  make preprod-verify   # Exercise installed stackemic-mcp through real stdio MCP"
	@echo "  make preprod-info     # Print installed stackemic-mcp distribution versions"
	@echo "  make release-check    # Run complete non-publishing local release preflight"
	@echo "  make docs-check       # Validate canonical documentation and examples"
	@echo "  make release-sync     # Update requirements and locks after a version change"
	@echo "  make docsdoc-bootstrap # Install pinned reference-capable Docsdoc locally"
	@echo "  make docsdoc-check    # Validate Docsdoc templates and generated-output drift"
	@echo "  make docsdoc-sync     # Regenerate Docsdoc outputs and require a clean generated diff"
	@echo "  make gen-endpoints    # Generate endpoints Markdown for the Starlette example"
	@echo "  make dev             # Run DevTools hot (no build)"
	@echo "  make devtools        # Run DevTools (build @lunisticai/stackemic, then Vite dev)"
	@echo "  make devtools-build  # Build the DevTools app for production"
	@echo "  make devtools-preview # Preview the built DevTools app (Vite preview)"
	@echo "  make vscode          # Install the local VSIX and open PROJECT in VS Code"
	@echo "  make clean-cache     # Remove Stackemic caches (user + ./.test-data)"
	@echo ""
	@echo "Example apps:"
	@echo "  examples/README.md                         # Run the example applications"

## Maintained Python unit and integration suites with required TypeScript artifacts
## Maintained suite: every optional package and service test is required, so none skips
test: export STACKEMIC_REQUIRE_OPTIONAL_TESTS = 1
test: ensure-python-test-env ensure-typescript-install ensure-typescript-build
	$(MAKE) test-node-toolchain
	$(PYTEST) $(MAINTAINED_PYTEST_ARGS)

## Python environment with every workspace package and extra the maintained suite needs
ensure-python-test-env:
	$(UV) sync --locked --all-packages --all-extras

test-node-toolchain:
	node --test tools/check_node_toolchain.test.mjs

## Full suite with deterministic frontend preparation
test-all:
	$(MAKE) test
	$(MAKE) test-e2e
	$(MAKE) test-webmcp-e2e

## Unit tests only (exclude integration)
test-unit:
	$(PYTEST) -m "not integration and not e2e and not benchmark"

## Integration tests only
test-integration:
	$(PYTEST) -m integration

## Prepared end-to-end lane; never relies on a stale TypeScript dist directory
test-e2e: ensure-typescript-install ensure-typescript-build
	$(PYTEST) -m e2e

test-webmcp-e2e: ensure-typescript-install ensure-typescript-build
	cd $(TYPESCRIPT_DIR) && npx playwright install --with-deps chromium
	cd $(TYPESCRIPT_DIR) && npm run test:e2e:webmcp

test-webmcp-native-e2e: ensure-typescript-install ensure-typescript-build
	cd $(TYPESCRIPT_DIR) && npx playwright install --with-deps chrome
	cd $(TYPESCRIPT_DIR) && npm run test:e2e:webmcp:native

## Node network end-to-end tests on Docker: separate processes, separate networks, a relay
test-network-e2e:
	$(PYTEST) packages/adapters/iroh/tests/e2e/test_network_docker_e2e.py -q

## Node network test between this machine and a distant one; needs STACKEMIC_E2E_RELAYS and STACKEMIC_E2E_REMOTE_LAUNCH
test-network-distant:
	STACKEMIC_E2E_RELAYS="$(STACKEMIC_E2E_RELAYS)" STACKEMIC_E2E_REMOTE_LAUNCH="$(STACKEMIC_E2E_REMOTE_LAUNCH)" \
		$(PYTEST) packages/adapters/iroh/tests/e2e/test_network_distant_e2e.py -q

## Node network end-to-end tests over the internet, from this machine, through a public https relay
STACKEMIC_E2E_INTERNET_RELAYS ?= https://euc1-1.relay.n0.iroh.link
test-network-internet:
	STACKEMIC_E2E_INTERNET_RELAYS="$(STACKEMIC_E2E_INTERNET_RELAYS)" \
		$(PYTEST) packages/adapters/iroh/tests/e2e/test_network_docker_e2e.py -k internet -q
	STACKEMIC_E2E_RELAYS="$(STACKEMIC_E2E_INTERNET_RELAYS)" \
		STACKEMIC_E2E_REMOTE_LAUNCH="sh packages/adapters/iroh/tests/e2e/docker_launch.sh" \
		$(PYTEST) packages/adapters/iroh/tests/e2e/test_network_distant_e2e.py -q

test-benchmarks:
	STACKEMIC_RUN_BENCHMARKS=1 $(PYTEST) packages/stackemic/tests/benchmarks packages/tooling/mcp-server/tests/benchmarks packages/adapters/fastmcp/tests/benchmarks -q

format:
	$(PYTHON) -m ruff check --select I --fix .
	$(PYTHON) -m ruff format .

format-check:
	$(PYTHON) -m ruff format --check .
	$(PYTHON) -m ruff check .
	$(PYTHON) tools/complexity_budget.py

typecheck-operations:
	$(PYTHON) -m mypy --config-file mypy-operations.ini

typecheck:
	$(PYTHON) tools/run_mypy.py

preprod-build:
	@command -v "$(UV)" >/dev/null 2>&1 || (echo "[preprod-build] uv is required"; exit 1)
	@echo "[preprod-build] Building local Stackemic MCP wheel set"
	@rm -rf "$(PREPROD_DIST_DIR)"
	@mkdir -p "$(PREPROD_DIST_DIR)"
	@set -eu; \
	for package_dir in $(PREPROD_PACKAGE_DIRS); do \
		rm -rf "$$package_dir/build"; \
		for egg_info in "$$package_dir"/src/*.egg-info; do \
			if [ -e "$$egg_info" ]; then rm -rf "$$egg_info"; fi; \
		done; \
		$(UV) build --quiet --wheel --out-dir "$(PREPROD_DIST_DIR)" "$$package_dir"; \
		rm -rf "$$package_dir/build"; \
		for egg_info in "$$package_dir"/src/*.egg-info; do \
			if [ -e "$$egg_info" ]; then rm -rf "$$egg_info"; fi; \
		done; \
	done
	$(UV) export --quiet --locked --package stackemic-mcp --no-dev --no-emit-project \
		$(PREPROD_NO_EMIT_FLAGS) > "$(PREPROD_RUNTIME_CONSTRAINTS)"

preprod-install: preprod-build
	@echo "[preprod-install] Installing stackemic-mcp uv tool from local wheels"
	@set -eu; \
		mcp_wheel="$$(ls "$(PREPROD_DIST_DIR)"/stackemic_mcp-*.whl | head -n 1)"; \
		stackemic_core_wheel="$$(ls "$(PREPROD_DIST_DIR)"/stackemic_core-*.whl | head -n 1)"; \
		fastmcp_wheel="$$(ls "$(PREPROD_DIST_DIR)"/stackemic_fastmcp-*.whl | head -n 1)"; \
		relay_wheel="$$(ls "$(PREPROD_DIST_DIR)"/stackemic_fastmcp_relay-*.whl | head -n 1)"; \
		$(UV) tool install --force "$$mcp_wheel" \
			--constraints "$(PREPROD_RUNTIME_CONSTRAINTS)" \
			--with "$$stackemic_core_wheel" \
			--with "$$fastmcp_wheel" \
			--with "$$relay_wheel"
	@$(MAKE) --no-print-directory preprod-verify

preprod-verify:
	@test -x "$(PREPROD_MCP_CLI)" || (echo "[preprod-verify] Missing executable: $(PREPROD_MCP_CLI)"; exit 1)
	@test -x "$(PREPROD_MCP_TOOL_PYTHON)" || (echo "[preprod-verify] Missing tool interpreter: $(PREPROD_MCP_TOOL_PYTHON)"; exit 1)
	"$(PREPROD_MCP_CLI)" --help >/dev/null
	$(PYTHON) packages/tooling/mcp-server/scripts/smoke_installed.py \
		--command "$(PREPROD_MCP_CLI)" \
		--workspace "$(PROJECT)"

preprod-info:
	@test -x "$(PREPROD_MCP_TOOL_PYTHON)" || (echo "[preprod-info] stackemic-mcp is not installed"; exit 1)
	@echo "command=$(PREPROD_MCP_CLI)"
	@echo "python=$(PREPROD_MCP_TOOL_PYTHON)"
	@cd / && "$(PREPROD_MCP_TOOL_PYTHON)" -c 'from importlib.metadata import version; print("stackemic-mcp=" + version("stackemic-mcp")); print("stackemic-core=" + version("stackemic-core")); print("stackemic-fastmcp=" + version("stackemic-fastmcp"))'

## Hermetic local release preflight; it never publishes or mutates release state
release-check:
	$(MAKE) release-static
	$(MAKE) release-devtools
	$(MAKE) release-python
	$(MAKE) release-packages
	$(MAKE) release-vscode
	$(MAKE) release-container
	$(MAKE) release-security

release-static:
	@test -z "$${UV_PROJECT_ENVIRONMENT:-}" || (echo "UV_PROJECT_ENVIRONMENT must be unset for release-check" >&2; exit 1)
	@git diff --quiet && git diff --cached --quiet && test -z "$$(git ls-files --others --exclude-standard)" || (echo "release-check requires a clean worktree" >&2; exit 1)
	@$(UV) --version | grep -Eq '^uv 0\.8\.13 '
	$(UV) lock --check
	$(UV) sync --locked --extra dev --extra all
	$(PYTHON) tools/check_release_versions.py
	$(PYTHON) tools/check_release_packages.py --metadata-only
	$(PYTHON) tools/check_mypy_policy.py
	$(PYTHON) tools/check_repository_tree.py
	$(PYTHON) tools/check_oss_readiness.py
	$(PYTHON) -m ruff check .
	$(MAKE) format-check
	$(MAKE) typecheck
	$(MAKE) typecheck-operations
	$(UV) run lint-imports
	bash tools/no_legacy_guard.sh
	bash tools/check_no_generated_artifacts.sh
	$(MAKE) docs-check
	$(MAKE) docsdoc-check
	$(UV) tool run --from pre-commit==4.3.0 pre-commit run actionlint --all-files

## Follow a version that `docsdoc bump` changed: internal requirements, packaged skill links, uv.lock
release-sync:
	python3 tools/sync_release_versions.py
	python3 tools/sync_packaged_skills.py

release-python:
	$(MAKE) test-all

release-packages:
	$(PYTHON) tools/check_release_packages.py --outdir dist-release/local-preflight/python --report build/release/local-preflight-dependency-closure.json
	$(PYTHON) -m twine check dist-release/local-preflight/python/*

release-typescript:
	node tools/check_node_toolchain.mjs
	mkdir -p build/release/npm
	$(MAKE) ensure-typescript-install ensure-typescript-build
	cd $(TYPESCRIPT_DIR) && npm run typecheck
	cd $(TYPESCRIPT_DIR) && npm test -- --coverage
	cd $(TYPESCRIPT_DIR) && npm run lint
	cd $(WEBMCP_TYPESCRIPT_DIR) && npm run typecheck
	cd $(TANSTACK_TYPESCRIPT_DIR) && npm run typecheck
	cd $(TYPESCRIPT_DIR) && npm pack --dry-run --ignore-scripts --json > $(CURDIR)/build/release/npm/typescript-pack-manifest.json
	$(PYTHON) tools/check_npm_pack_manifest.py --manifest build/release/npm/typescript-pack-manifest.json --package-json $(TYPESCRIPT_DIR)/package.json --report build/release/npm/typescript-pack-report.json --require-release-contract
	cd $(WEBMCP_TYPESCRIPT_DIR) && npm pack --dry-run --ignore-scripts --json > $(CURDIR)/build/release/npm/webmcp-pack-manifest.json
	$(PYTHON) tools/check_npm_pack_manifest.py --manifest build/release/npm/webmcp-pack-manifest.json --package-json $(WEBMCP_TYPESCRIPT_DIR)/package.json --report build/release/npm/webmcp-pack-report.json --require-release-contract
	cd $(TANSTACK_TYPESCRIPT_DIR) && npm pack --dry-run --ignore-scripts --json > $(CURDIR)/build/release/npm/tanstack-pack-manifest.json
	$(PYTHON) tools/check_npm_pack_manifest.py --manifest build/release/npm/tanstack-pack-manifest.json --package-json $(TANSTACK_TYPESCRIPT_DIR)/package.json --report build/release/npm/tanstack-pack-report.json --require-release-contract

release-devtools: release-typescript
	node tools/check_node_toolchain.mjs
	cd $(DEVTOOLS_DIR) && npm ci
	cd $(DEVTOOLS_DIR) && npm run typecheck
	cd $(DEVTOOLS_DIR) && npm test -- --coverage
	cd $(DEVTOOLS_DIR) && npm run typecheck:vite-config
	cd $(DEVTOOLS_DIR) && npm run lint
	cd $(DEVTOOLS_DIR) && npx playwright install chromium
	cd $(DEVTOOLS_DIR) && CI=1 npm run test:e2e
	cd $(DEVTOOLS_DIR) && npm run build
	cd $(DEVTOOLS_DIR) && npm run test:smoke
	mkdir -p build/release/npm
	cd $(DEVTOOLS_DIR) && npm pack --dry-run --ignore-scripts --json > $(CURDIR)/build/release/npm/devtools-pack-manifest.json
	$(PYTHON) tools/check_npm_pack_manifest.py --manifest build/release/npm/devtools-pack-manifest.json --package-json $(DEVTOOLS_DIR)/package.json --report build/release/npm/devtools-pack-report.json --require-release-contract

release-vscode:
	node tools/check_node_toolchain.mjs
	cd $(VSCODE_DIR) && npm ci
	cd $(VSCODE_DIR) && npm test
	cd $(VSCODE_DIR) && npm run typecheck
	$(PYTHON) -m ensurepip --upgrade
	cd $(VSCODE_DIR) && PYTHON=$(CURDIR)/.venv/bin/python npm run package:vsix
	$(PYTHON) tools/verify_vscode_vsix.py --vsix $(VSCODE_VSIX) --output-dir $(VSCODE_DIR)/dist

release-container:
	@set -eu; \
	export STACKEMIC_CONTAINER_SMOKE_TOKEN="$$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"; \
	export STACKEMIC_IMAGE=$(RELEASE_IMAGE); \
	export STACKEMIC_RELEASE_VERSION=$$(cat version.txt); \
	export STACKEMIC_RELEASE_REVISION=$$(git rev-parse HEAD); \
	export SOURCE_DATE_EPOCH=$$(git show -s --format=%ct HEAD); \
	export COMPOSE_PROJECT_NAME=$(RELEASE_COMPOSE_PROJECT); \
	export STACKEMIC_HOST_PORT=0; \
	export OTEL_HEALTH_HOST_PORT=0; \
	trap 'docker compose -f deploy/docker-compose.yml down -v --remove-orphans' EXIT INT TERM; \
	mkdir -p build/release/container; \
	$(PYTHON) tools/verify_container_reproducibility.py \
		--version "$$STACKEMIC_RELEASE_VERSION" \
		--revision "$$STACKEMIC_RELEASE_REVISION" \
		--source-date-epoch "$$SOURCE_DATE_EPOCH" \
		--report build/release/container/reproducibility.json; \
	docker compose -f deploy/docker-compose.yml build; \
	deploy/exercise_container_baseline.sh

release-security:
	mkdir -p build
	npm ci --prefix examples/minimal_app/frontend
	$(UV) export --locked --all-extras --no-hashes --format requirements-txt --output-file build/requirements-audit.txt
	$(UV) tool run --from pip-audit==2.9.0 pip-audit -r build/requirements-audit.txt --skip-editable --no-deps --disable-pip
	npm audit --prefix $(TYPESCRIPT_DIR) --audit-level=low
	npm audit --prefix $(DEVTOOLS_DIR) --audit-level=low
	npm audit --prefix $(VSCODE_DIR) --audit-level=low
	npm audit --prefix examples/minimal_app/frontend --audit-level=low
	UV_PROJECT_ENVIRONMENT=build/release-security-venv $(UV) sync --locked --all-packages --extra all --extra redis --no-dev
	$(UV) tool run --from cyclonedx-bom==7.1.0 cyclonedx-py environment build/release-security-venv/bin/python --output-reproducible --output-file build/sbom-python.json
	npm sbom --prefix $(TYPESCRIPT_DIR) --omit=dev --sbom-format=spdx > build/sbom-typescript.json
	npm sbom --prefix $(DEVTOOLS_DIR) --omit=dev --sbom-format=spdx > build/sbom-devtools.json
	npm sbom --prefix $(VSCODE_DIR) --omit=dev --sbom-format=spdx > build/sbom-vscode.json
	npm sbom --prefix examples/minimal_app/frontend --omit=dev --sbom-format=spdx > build/sbom-minimal-frontend.json
	$(PYTHON) tools/check_dependency_licenses.py .github/dependency-license-allowlist.txt .github/dependency-license-overrides.json .github/dependency-license-copyleft-exceptions.json build/sbom-python.json build/sbom-typescript.json build/sbom-devtools.json build/sbom-vscode.json build/sbom-minimal-frontend.json
	docker run --rm -v "$(CURDIR):/repo:ro" -v "$(GIT_COMMON_DIR):$(GIT_COMMON_DIR):ro" -w /repo zricethezav/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f git --redact --verbose
	docker run --rm -v /var/run/docker.sock:/var/run/docker.sock aquasec/trivy:0.73.0@sha256:7cced7cae583819fc7806d4cbc0dbbc7cad18b99f7d3e235192e6da8c091045c image --exit-code 1 --severity HIGH,CRITICAL --ignore-unfixed $(RELEASE_IMAGE)

docs-check:
	$(PYTHON) tools/check_documentation.py
	$(PYTHON) tools/check_docs_topology.py --all
	$(PYTHON) -m py_compile \
		examples/minimal_app/src/minimal_app/app.py \
		examples/production_baseline/src/production_baseline/app.py \
		examples/quickstart.py

docsdoc-bootstrap:
	$(UV) venv --python 3.13 .venv-docsdoc
	$(UV) pip install --no-sources --python .venv-docsdoc/bin/python -r .docsdoc/requirements.txt
	$(PYTHON) tools/check_docsdoc_sync.py --probe

docsdoc-check:
	$(PYTHON) tools/check_docsdoc_sync.py

docsdoc-sync:
	$(PYTHON) tools/check_docsdoc_sync.py --apply
	git diff --exit-code -- \
		docs/user docs/developer \
		.agents/skills

## Generate endpoints Markdown for the Starlette demo app
gen-endpoints:
	mkdir -p build
	PYTHONPATH=examples/minimal_app/src $(UV) run python -m stackemic.tooling.cli endpoints \
		--module minimal_app.domains.items.stack \
		--stack-factory Stack \
		--models Item \
		--base-url /api \
		--output build/minimal_app-endpoints.md

# ---------- DevTools (packages/apps/devtools) ----------
# Default DevTools port
PORT ?= 5174

ifeq ($(OS),Windows_NT)
# The recipe is for cmd.exe. GNU Make prefers a sh.exe that it finds on the PATH.
ensure-typescript-install: SHELL := cmd.exe
ensure-typescript-install: .SHELLFLAGS := /C
ensure-typescript-install:
	@if not exist "$(TYPESCRIPT_DIR)\node_modules" (echo [make] installing typescript dependencies && cd /d "$(TYPESCRIPT_DIR)" && npm ci)
	@if not exist "$(WEBMCP_TYPESCRIPT_DIR)\node_modules" (echo [make] installing WebMCP client dependencies && cd /d "$(WEBMCP_TYPESCRIPT_DIR)" && npm ci)
	@if not exist "$(TANSTACK_TYPESCRIPT_DIR)\node_modules" (echo [make] installing TanStack client dependencies && cd /d "$(TANSTACK_TYPESCRIPT_DIR)" && npm ci)

ensure-typescript-build:
	@echo [make] building @lunisticai/stackemic for workspace consumption
	@cd /d "$(TYPESCRIPT_DIR)" && npm run build
	@echo [make] building @lunisticai/stackemic-webmcp for workspace consumption
	@cd /d "$(WEBMCP_TYPESCRIPT_DIR)" && npm run build
	@echo [make] building @lunisticai/stackemic-tanstack for workspace consumption
	@cd /d "$(TANSTACK_TYPESCRIPT_DIR)" && npm run build
else
ensure-typescript-install:
	@if [ ! -d $(TYPESCRIPT_DIR)/node_modules ]; then echo "[make] installing typescript dependencies"; cd $(TYPESCRIPT_DIR) && npm ci; fi
	@if [ ! -d $(WEBMCP_TYPESCRIPT_DIR)/node_modules ]; then echo "[make] installing WebMCP client dependencies"; cd $(WEBMCP_TYPESCRIPT_DIR) && npm ci; fi
	@if [ ! -d $(TANSTACK_TYPESCRIPT_DIR)/node_modules ]; then echo "[make] installing TanStack client dependencies"; cd $(TANSTACK_TYPESCRIPT_DIR) && npm ci; fi

ensure-typescript-build:
	@echo "[make] building @lunisticai/stackemic for workspace consumption"
	@cd $(TYPESCRIPT_DIR) && npm run build
	@echo "[make] building @lunisticai/stackemic-webmcp for workspace consumption"
	@cd $(WEBMCP_TYPESCRIPT_DIR) && npm run build
	@echo "[make] building @lunisticai/stackemic-tanstack for workspace consumption"
	@cd $(TANSTACK_TYPESCRIPT_DIR) && npm run build
endif

ensure-devtools-install:
	@if [ ! -d $(DEVTOOLS_DIR)/node_modules ] || [ ! -f $(DEVTOOLS_DIR)/node_modules/@lunisticai/stackemic/package.json ]; then echo "[make] installing devtools dependencies"; rm -rf $(DEVTOOLS_DIR)/node_modules; cd $(DEVTOOLS_DIR) && npm ci; fi

ensure-vscode-install:
	@if [ ! -d $(VSCODE_DIR)/node_modules ] || [ ! -x $(VSCODE_DIR)/node_modules/.bin/vsce ]; then \
		echo "[make] installing vscode extension dependencies"; \
		cd $(VSCODE_DIR) && npm ci; \
	elif ! (cd $(VSCODE_DIR) && npm list --production --parseable --depth=99999 --loglevel=error >/dev/null 2>&1); then \
		echo "[make] repairing vscode extension dependencies"; \
		rm -rf $(VSCODE_DIR)/node_modules; \
		cd $(VSCODE_DIR) && npm ci; \
	fi

bootstrap-clean:
	@echo "[make] removing frontend build artifacts and node_modules"
	@rm -rf $(TYPESCRIPT_DIR)/node_modules $(TYPESCRIPT_DIR)/dist $(WEBMCP_TYPESCRIPT_DIR)/node_modules $(WEBMCP_TYPESCRIPT_DIR)/dist $(TANSTACK_TYPESCRIPT_DIR)/node_modules $(TANSTACK_TYPESCRIPT_DIR)/dist packages/apps/devtools/node_modules packages/apps/devtools/dist
	@echo "[make] reinstalling lockfile-pinned dependencies"
	@cd $(TYPESCRIPT_DIR) && npm ci
	@cd $(WEBMCP_TYPESCRIPT_DIR) && npm ci
	@cd $(TANSTACK_TYPESCRIPT_DIR) && npm ci
	@cd $(DEVTOOLS_DIR) && npm ci

# Hot dev: use already installed dependencies and built client; never install or build.
dev:
	@if [ ! -x $(DEVTOOLS_DIR)/node_modules/.bin/vite ] || [ ! -f $(DEVTOOLS_DIR)/node_modules/@lunisticai/stackemic/package.json ] || [ ! -f $(DEVTOOLS_DIR)/node_modules/@lunisticai/stackemic/dist/node.js ]; then \
		echo "[make] DevTools dependencies or client artifacts missing; run make devtools to prepare them"; \
		exit 1; \
	fi
	@echo "[make] cleaning stale compiled JS in packages/apps/devtools/src"
	@find packages/apps/devtools/src -path packages/apps/devtools/src/generated -prune -o -type f -name "*.js" -delete || true
	@echo "[make] running DevTools (hot reload, no client build) on port $(PORT)"
	@cd $(DEVTOOLS_DIR) && PORT="$(PORT)" npm run dev -- --host

devtools:
	@echo "[make] cleaning stale compiled JS in packages/apps/devtools/src"
	@find packages/apps/devtools/src -path packages/apps/devtools/src/generated -prune -o -type f -name "*.js" -delete || true
	@$(MAKE) ensure-typescript-install
	@$(MAKE) ensure-devtools-install
	@echo "[make] building @lunisticai/stackemic for workspace consumption"
	@cd $(TYPESCRIPT_DIR) && npm run build
	@cd $(DEVTOOLS_DIR) && PORT="$(PORT)" npm run dev -- --host

devtools-build:
	@$(MAKE) ensure-typescript-install
	@$(MAKE) ensure-devtools-install
	@echo "[make] building @lunisticai/stackemic"
	@cd $(TYPESCRIPT_DIR) && npm run build
	@cd $(DEVTOOLS_DIR) && npm run build

devtools-preview:
	@$(MAKE) ensure-typescript-install
	@$(MAKE) ensure-devtools-install
	@echo "[make] building @lunisticai/stackemic"
	@cd $(TYPESCRIPT_DIR) && npm run build
	@cd $(DEVTOOLS_DIR) && npm run preview -- --port $(PORT)

vscode:
	@$(MAKE) ensure-vscode-install
	@echo "[make] packaging VSIX with bundled Stackemic LSP server"
	@cd $(VSCODE_DIR) && npm run package:vsix
	@echo "[make] installing $(abspath $(VSCODE_VSIX))"
	@$(CODE) --install-extension "$(abspath $(VSCODE_VSIX))" --force
	@echo "[make] opening $(abspath $(PROJECT))"
	@$(CODE) --new-window "$(abspath $(PROJECT))"

.PHONY: clean-cache
clean-cache:
	@echo "[clean] removing test cache ./.test-data/stackemic-cache"
	@rm -rf .test-data/stackemic-cache || true
	@mkdir -p .test-data/stackemic-cache
	@echo "[clean] removing user cache projects via @lunisticai/stackemic"
	@cd $(TYPESCRIPT_DIR) && npm run build >/dev/null 2>&1
	@node -e "(async ()=>{try{const m=await import('./packages/clients/typescript/dist/node.js');const fs=require('fs');const p=m.getProjectsDir();console.log('[clean] '+p);fs.rmSync(p,{recursive:true,force:true});}catch(e){console.error(String(e&&e.message||e))}})()"
	@echo "[clean] done"
