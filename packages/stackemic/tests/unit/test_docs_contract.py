from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path


def test_docs_remove_implicit_internal_surface_language() -> None:
    root = Path(__file__).resolve().parents[4]
    production = (
        (root / "docs/user/09-operate/03-production.md").read_text(encoding="utf-8").lower()
    )
    ci = (root / "docs/developer/03-operations/01-ci.md").read_text(encoding="utf-8").lower()
    docs_index = (root / "docs/README.md").read_text(encoding="utf-8")
    assert "runtime_tools=true" not in ci
    assert "always mounted" not in production
    assert "InternalSurfaceConfig" not in docs_index
    assert 'runtime tools: `mode="auto"`' in docs_index


def test_docs_do_not_describe_raw_readiness_detail() -> None:
    root = Path(__file__).resolve().parents[4]
    production = (
        (root / "docs/user/09-operate/03-production.md").read_text(encoding="utf-8").lower()
    )
    assert "detail: str(exc)" not in production
    assert "ok" in production and "code" in production and "checked_at" in production


def test_telemetry_docs_reference_explicit_bootstrap() -> None:
    root = Path(__file__).resolve().parents[4]
    telemetry = (root / "docs/user/09-operate/07-observability.md").read_text(encoding="utf-8")
    assert "from stackemic.plugins.telemetry import Telemetry" in telemetry
    assert "plugins=[Telemetry(" in telemetry
    assert "automatic database tracing" in telemetry
    assert "stackemic.errors.by_failure_code" in telemetry


def test_canonical_docs_do_not_reference_logging_plugin_activation() -> None:
    root = Path(__file__).resolve().parents[4]
    production_features = (root / "docs/user/09-operate/03-production.md").read_text(
        encoding="utf-8"
    )
    plugins_readme = (root / "packages/plugins/README.md").read_text(encoding="utf-8")
    assert "LoggingPlugin" not in production_features
    assert "LoggingPlugin" not in plugins_readme


def test_core_namespace_readmes_moved_to_package_boundaries() -> None:
    root = Path(__file__).resolve().parents[4]
    assert not (root / "packages/stackemic/src/stackemic/plugins/README.md").exists()
    assert not (root / "packages/stackemic/src/stackemic/adapters/README.md").exists()
    assert (root / "packages/plugins/README.md").exists()
    assert (root / "packages/adapters/README.md").exists()


def test_distribution_readmes_describe_flat_source_roots() -> None:
    root = Path(__file__).resolve().parents[4]
    adapters = (root / "packages/adapters/README.md").read_text(encoding="utf-8")
    plugins = (root / "packages/plugins/README.md").read_text(encoding="utf-8")

    assert "src/stackemic/adapters/<namespace>/" not in adapters
    assert "src/stackemic/plugins/example/" not in plugins
    assert "Transport manifests map one fully qualified package name to `src/`" in adapters
    assert '"stackemic.plugins.example" = "src"' in plugins


def test_architecture_names_new_modules() -> None:
    root = Path(__file__).resolve().parents[4]
    architecture = (root / "ARCHITECTURE.md").read_text(encoding="utf-8")
    for token in (
        "runtime/boot/config/plugins.py",
        "runtime/http/normalization.py",
        "runtime/boot/config/options.py",
        "runtime/internal/adapter_surfaces.py",
        "core/schema/field_metadata.py",
        "core/execution/pipeline.py",
        "core/schema/endpoint.py",
        "transport/endpoint.py",
        "packages/adapters/starlette/src/projection.py",
        "packages/adapters/starlette/src/request.py",
        "runtime/codegen/artifacts/client_generation/schema_export.py",
        "runtime/codegen/artifacts/client_generation/export/endpoints.py",
        "runtime/codegen/artifacts/client_generation/export/router_annotations.py",
        "runtime/codegen/artifacts/client_generation/export/openapi_annotations.py",
        "runtime/codegen/artifacts/client_generation/export/stacks.py",
        "runtime/codegen/artifacts/client_generation/export/write.py",
        "tooling/commands/catalog/command.py",
    ):
        assert token in architecture
    assert "core/pipeline_dispatch.py" not in architecture
    assert not (root / "packages/stackemic/src/stackemic/core/pipeline_dispatch.py").exists()
    assert not (root / "packages/stackemic/src/stackemic/core/methods").exists()


def test_durable_job_docs_reject_callable_queue_contract() -> None:
    root = Path(__file__).resolve().parents[4]
    jobs = (root / "docs/user/06-capabilities/05-durable-jobs.md").read_text(encoding="utf-8")
    assert "at least once" in jobs
    assert "no bound `Session`" in jobs
    assert "@job" in jobs
    assert "@job(queue=" in jobs
    assert "self.background_tasks.add_task" not in jobs


def test_canonical_guidance_rejects_removed_background_and_stale_commit_contracts() -> None:
    root = Path(__file__).resolve().parents[4]
    guidance_roots = (
        root / ".docsdoc/templates",
        root / ".agents/skills",
        root / "docs/user",
    )
    forbidden = (
        "self.background_tasks",
        "explicit commit inside a called method still commits early",
        "early `Session.commit()` inside a called method still commits early",
    )
    violations: list[str] = []

    for guidance_root in guidance_roots:
        if not guidance_root.exists():
            continue
        for path in guidance_root.rglob("*"):
            if path.suffix not in {".md", ".mdx"} or not path.is_file():
                continue
            contents = path.read_text(encoding="utf-8")
            for token in forbidden:
                if token in contents:
                    violations.append(f"{path.relative_to(root)}: {token}")

    assert violations == []


def test_file_upload_docs_reject_unverified_formats() -> None:
    root = Path(__file__).resolve().parents[4]
    uploads = (
        (root / "docs/user/06-capabilities/03-file-uploads.md").read_text(encoding="utf-8").lower()
    )

    assert "svg" in uploads
    assert "html" in uploads
    assert "unknown extensions" in uploads
    assert "supported" in uploads


def test_docs_and_examples_do_not_reference_removed_manifest_or_project_commands() -> None:
    root = Path(__file__).resolve().parents[4]
    checked_files = (
        root / "README.md",
        root / "ARCHITECTURE.md",
        root / "docs/user/09-operate/06-bootstrap.md",
        root / "docs/developer/03-operations/02-releasing.md",
        root / "packages/stackemic/src/stackemic/tooling/README.md",
        root / "examples/minimal_app/README.md",
        root / "examples/minimal_app/frontend/README.md",
    )
    for file_path in checked_files:
        contents = file_path.read_text(encoding="utf-8")
        assert "stackemic.project.json" not in contents
        assert "stackemic-gen" not in contents
        assert "doctor --config" not in contents
        assert "release-verify.yml" not in contents


def test_architecture_docs_do_not_reference_removed_adapter_or_telemetry_imports() -> None:
    root = Path(__file__).resolve().parents[4]
    execution = (root / "docs/developer/01-architecture/04-request-pipeline.md").read_text(
        encoding="utf-8"
    )
    layout = (root / "docs/developer/01-architecture/01-overview.md").read_text(encoding="utf-8")
    bootstrap = (root / "docs/user/09-operate/06-bootstrap.md").read_text(encoding="utf-8")
    assert "packages/stackemic/src/stackemic/adapters/starlette.py" not in execution
    assert "instrument_stackemic" not in layout
    assert "stackemic.plugins.telemetry" in layout
    assert "stackemic.project.json" not in bootstrap
    assert (
        'Pass the required project key as `Stackemic("my-project-key", ...)` and use that same key as `projectKey` in the Vite plugin for local frontend DX.'
        in bootstrap
    )
    assert (
        "Read artifacts from `http://<backend>/_stackemic/artifacts` only for explicit sync/export flows; do not pass a manifest file."
        in bootstrap
    )


def test_readme_uses_project_key_vite_dx() -> None:
    root = Path(__file__).resolve().parents[4]
    readme = (root / "README.md").read_text(encoding="utf-8")
    js_client = (root / "docs/user/06-capabilities/11-client-artifacts.md").read_text(
        encoding="utf-8"
    )
    examples_readme = (root / "examples/minimal_app/README.md").read_text(encoding="utf-8")
    minimal_vite = (root / "examples/minimal_app/frontend/vite.config.ts").read_text(
        encoding="utf-8"
    )

    assert 'projectKey: "tasks"' in readme
    assert "@lunisticai/stackemic/vite" in readme
    assert "devServerUrl:" not in readme
    assert 'projectKey: "users-api"' in js_client
    assert "stackemic({ project_key:" not in readme
    assert "stackemic({ project_key:" not in js_client
    assert "stackemic({ project_key:" not in examples_readme
    assert "stackemic({ project_key:" not in minimal_vite


def test_user_facing_js_docs_import_generated_stack_exports() -> None:
    root = Path(__file__).resolve().parents[4]
    checked_files = (
        root / "docs/user/06-capabilities/11-client-artifacts.md",
        root / "docs/user/06-capabilities/10-generated-clients.md",
        root / "examples/minimal_app/README.md",
        root / "examples/minimal_app/frontend/README.md",
        root / "examples/minimal_app/frontend/src/main.ts",
        root / "examples/minimal_app/frontend/vite.config.ts",
        root / "packages/apps/devtools/README.md",
    )

    for file_path in checked_files:
        contents = file_path.read_text(encoding="utf-8")
        assert "import artifacts from" not in contents
        assert "createStackemicClient(artifacts" not in contents
        assert "createStackemicTanstackPlugin(artifacts" not in contents

    frontend = (root / "examples/minimal_app/frontend/src/main.ts").read_text(encoding="utf-8")
    vite_config = (root / "examples/minimal_app/frontend/vite.config.ts").read_text(
        encoding="utf-8"
    )
    assert "from 'stackemic'" in frontend
    assert "from './stackemic'" not in frontend
    assert "projectKey" in vite_config
    assert "project_key:" not in vite_config


def test_contributing_does_not_reference_removed_migration_commands() -> None:
    root = Path(__file__).resolve().parents[4]
    contributing = (root / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert "migrate autogen" not in contributing
    assert "migrate apply" not in contributing


def test_canonical_docs_describe_release_dependency_and_ci_supported_paths() -> None:
    root = Path(__file__).resolve().parents[4]
    docs_index = (root / "docs/README.md").read_text(encoding="utf-8")
    releasing = (root / "docs/developer/03-operations/02-releasing.md").read_text(encoding="utf-8")
    environment = (root / "docs/user/01-start/01-install.md").read_text(encoding="utf-8")
    frontend_setup = (root / "docs/user/02-tutorial/09-plugins.md").read_text(encoding="utf-8")
    production = (root / "docs/user/09-operate/03-production.md").read_text(encoding="utf-8")
    security = (root / "docs/user/09-operate/02-security.md").read_text(encoding="utf-8")
    telemetry = (root / "docs/user/09-operate/07-observability.md").read_text(encoding="utf-8")

    assert (
        "correctness lane excludes benchmarks; warnings run in a dedicated strict lane"
        in docs_index
    )
    assert "route resilience" in docs_index
    assert "typed adapter coercion only" in docs_index
    assert "fail-closed contract with explicit export errors only" in docs_index
    assert "explicit `SchedulerConfig` contract" in docs_index
    assert "python packages/stackemic/tests/e2e/python_wheel_consumer_smoke.py" in releasing
    assert (
        'TYPESCRIPT_TARBALL_PATH="$REPO_ROOT/packages/clients/typescript/'
        '$TYPESCRIPT_TARBALL_NAME"' in releasing
    )
    assert (
        'DEVTOOLS_TARBALL_PATH="$REPO_ROOT/packages/apps/devtools/$DEVTOOLS_TARBALL_NAME"'
        in releasing
    )
    assert 'npm install "$TYPESCRIPT_TARBALL_PATH" "$DEVTOOLS_TARBALL_PATH"' in releasing
    assert "uv" in environment
    # Node/npm pins moved to the Frontend Client Guide (D8: one owner per contract);
    # the tutorial's final chapter must still hand the reader to that page.
    generated_clients = " ".join(
        (root / "docs/user/06-capabilities/10-generated-clients.md")
        .read_text(encoding="utf-8")
        .split()
    )
    assert "Node.js `>=24.18 <25`" in generated_clients
    assert "npm `>=11.5.1 <12`" in generated_clients
    assert "10-generated-clients.md" in frontend_setup
    assert "request_timeout_seconds" in production
    assert "streaming preflight through response readiness" in production
    assert "active stream lifetime is unbounded" in production
    assert "ExportContractError" in production
    assert 'resilience={"timeout_seconds": 5}' in security
    assert "TypeAdapter" in security
    assert "Telemetry(enabled=True, required=True)" in telemetry


def test_pipeline_describes_named_runtime_outputs() -> None:
    root = Path(__file__).resolve().parents[4]
    pipeline = (root / "docs/developer/01-architecture/04-request-pipeline.md").read_text(
        encoding="utf-8"
    )

    assert "one shared config graph and one `AdapterContext` per named output" in pipeline
    assert "consume the same `AdapterContext` contract for their output" in pipeline


def test_adapter_docs_cover_plural_outputs_and_plugin_context_names() -> None:
    root = Path(__file__).resolve().parents[4]
    runtime_adapters = (root / "docs/user/10-reference/14-adapter-outputs.md").read_text(
        encoding="utf-8"
    )
    adapters_readme = (root / "packages/adapters/README.md").read_text(encoding="utf-8")

    assert (
        "default primary ASGI adapter output is discovered from adapter package entry"
        in runtime_adapters
    )
    assert "adapters=[StarletteAdapter(), SwaggerAdapter()" in runtime_adapters
    assert "adapters=[FastMCPAdapter()]" in runtime_adapters
    assert "adapters=[StarletteAdapter(), SwaggerAdapter(target_base_url=" in runtime_adapters
    assert "adapters=[FastAPIAdapter(), FastMCPAdapter()]" in runtime_adapters
    assert "explicit server-only or mount-only list falls back" in runtime_adapters
    assert "does not publish model HTTP" in runtime_adapters
    assert '`output_kind = "asgi"` for the primary output' in runtime_adapters
    assert "runtime.outputs" in runtime_adapters
    assert "runtime.adapter_contexts" in runtime_adapters
    assert "`/_stackemic/swagger/`" in runtime_adapters
    assert "`/_stackemic/swagger/openapi.json`" in runtime_adapters
    assert '`"server"`, `"mount"`, and `"client"`' in runtime_adapters
    assert "adapter=FastMCPAdapter()" not in runtime_adapters
    assert "PluginContext.adapter_name" not in runtime_adapters

    assert "adapters=[FastAPIAdapter()]" in adapters_readme
    assert "FastMCP-only list falls back to core's internal" in adapters_readme

    # Endpoint `self` capabilities moved with the reader-focused restructure:
    # 05-functionalities/02-jobs/01-runtime-capabilities -> 04-basics/07-endpoint-context.
    runtime_capabilities = (
        root / ".docsdoc/templates/user/04-basics/07-endpoint-context.mdx"
    ).read_text(encoding="utf-8")
    assert "self.capabilities" in runtime_capabilities
    assert "self.ctx" in runtime_capabilities
    assert "self.plugins.mcp" in runtime_capabilities
    assert "self.ctx.mcp" not in runtime_capabilities
    assert "self.mcp" not in runtime_capabilities


def test_runtime_capability_docs_forbid_flat_mcp_state() -> None:
    root = Path(__file__).resolve().parents[4]
    checked_files = [
        root / "docs/user/10-reference/16-plugin-contracts.md",
        root / "docs/user/10-reference/14-adapter-outputs.md",
        root / "packages/adapters/fastmcp/README.md",
        root / ".docsdoc/templates/user/08-adapters/03-fastmcp.mdx",
        root / ".docsdoc/templates/user/04-basics/07-endpoint-context.mdx",
    ]
    for file_path in checked_files:
        contents = file_path.read_text(encoding="utf-8")
        assert "request.state.mcp_" not in contents
        assert 'ExecutionRequest.state["mcp_' not in contents
        assert "mcp_session_id" not in contents


def test_fastmcp_docs_do_not_recommend_raw_runtime_outputs_path() -> None:
    root = Path(__file__).resolve().parents[4]
    checked_files = (
        root / "docs/user/10-reference/14-adapter-outputs.md",
        root / "packages/adapters/fastmcp/README.md",
    )

    for file_path in checked_files:
        contents = file_path.read_text(encoding="utf-8")
        assert 'runtime.outputs["fastmcp"].target.servers' not in contents
        assert "app.mcp" in contents


def test_docs_cover_installed_app_launcher_contract() -> None:
    root = Path(__file__).resolve().parents[4]
    runtime_adapters = (root / "docs/user/10-reference/14-adapter-outputs.md").read_text(
        encoding="utf-8"
    )
    runtime_bootstrap = (root / "docs/user/09-operate/06-bootstrap.md").read_text(encoding="utf-8")
    cli_readme = (root / "packages/adapters/cli/README.md").read_text(encoding="utf-8")
    fastmcp_readme = (root / "packages/adapters/fastmcp/README.md").read_text(encoding="utf-8")
    asgi_readme = (root / "packages/stackemic/src/stackemic/adapters/asgi/README.md").read_text(
        encoding="utf-8"
    )

    merged = "\n".join(
        (runtime_adapters, runtime_bootstrap, cli_readme, fastmcp_readme, asgi_readme)
    )
    assert 'project.entry-points."stackemic.apps"' in merged
    assert "stackemic.adapters.cli.launcher:main" in merged
    assert "stackemic.adapters.fastmcp.launcher:main" in merged
    assert "stackemic.adapters.asgi.launcher:main" in merged
    assert "do not need" in runtime_adapters
    assert "stackemic tool cli install ." in runtime_adapters
    assert "stackemic tool mcp install . --server support" in runtime_adapters
    assert "stackemic tool upgrade shop" in runtime_adapters
    assert "stackemic mcp setup shop" in runtime_adapters
    assert "stackemic mcp remove shop" in runtime_adapters
    assert "--client" not in runtime_adapters
    assert "core application-runtime service" in cli_readme
    assert "application-runtime service" in fastmcp_readme
    assert "thin control clients" in asgi_readme
    assert "do not resolve, proxy, or assemble" in asgi_readme
    assert "same event loop, lifespan, application object" in asgi_readme


def test_application_docs_declare_canonical_file_exports_without_mcp_server_fallback() -> None:
    root = Path(__file__).resolve().parents[4]
    resolver_module = "stackemic.runtime.application_service.file_exports"
    checked_files = (
        root / ".docsdoc/templates/user/02-tutorial/01-first-app.mdx",
        root / ".docsdoc/templates/user/02-tutorial/03-cli.mdx",
        root / ".docsdoc/templates/user/02-tutorial/04-mcp.mdx",
        root / ".docsdoc/templates/user/02-tutorial/05-project-task-hybrid.mdx",
        root / ".docsdoc/templates/user/02-tutorial/06-task-comments.mdx",
        root / ".docsdoc/templates/user/02-tutorial/07-shared-report-service.mdx",
        root / ".docsdoc/templates/user/02-tutorial/08-reporting-orbit.mdx",
        root / ".docsdoc/templates/user/05-composition/09-app-architecture.mdx",
        root / ".docsdoc/templates/user/10-reference/14-adapter-outputs.mdx",
        root / ".docsdoc/templates/user/08-adapters/03-fastmcp.mdx",
        root / ".docsdoc/templates/developer/02-extensions/03-fastmcp.mdx",
        root / "packages/adapters/cli/README.md",
        root / "packages/adapters/fastmcp/README.md",
        root / "packages/stackemic/src/stackemic/adapters/asgi/README.md",
        root / "packages/stackemic/src/stackemic/adapters/sdk/README.md",
        root / "packages/tooling/mcp-server/README.md",
    )
    payload_pattern = re.compile(r"^_stackemic_applications/[0-9a-f]{64}$")
    flat_examples = 0
    src_examples = 0
    for file_path in checked_files:
        contents = file_path.read_text(encoding="utf-8")
        assert "mcp_server" not in contents, (
            f"{file_path}: mcp_server fallback filename or metadata remains"
        )
        for block in re.findall(r"(?ms)^```toml[^\n]*\n(.*?)^```$", contents):
            try:
                parsed = tomllib.loads(block)
            except tomllib.TOMLDecodeError:
                continue
            groups = parsed.get("project", {}).get("entry-points", {})
            wheel = (
                parsed.get("tool", {})
                .get("hatch", {})
                .get("build", {})
                .get("targets", {})
                .get("wheel", {})
            )
            package = None
            if wheel and set(wheel) != {"include", "dev-mode-dirs", "sources"}:
                assert set(wheel) == {"packages"}, (
                    f"{file_path}: wheels use the flat or the src application manifest"
                )
                packages = wheel["packages"]
                assert len(packages) == 1 and re.fullmatch(r"src/[A-Za-z_]\w*", packages[0]), (
                    f"{file_path}: src wheels ship exactly one src package"
                )
                package = packages[0].removeprefix("src/")
            adapter_entries = groups.get("stackemic.adapter-applications")
            if adapter_entries is not None:
                assert adapter_entries, f"{file_path}: empty adapter-applications group"
                for name, value in adapter_entries.items():
                    interface = name.split(".", 2)[1] if name.count(".") >= 1 else ""
                    if package is not None or value != f"{resolver_module}:adapter_application":
                        assert re.fullmatch(rf"[A-Za-z_]\w*\.{interface}:[A-Za-z_]\w*", value), (
                            f"{file_path}: adapter applications use the flat loader value or "
                            "'<package>.<interface>:<export>'"
                        )
                        if package is not None:
                            assert value.startswith(f"{package}."), (
                                f"{file_path}: src adapter modules live in the shipped package"
                            )
            app_entries = groups.get("stackemic.apps")
            if app_entries is not None:
                assert app_entries, f"{file_path}: empty stackemic.apps group"
                for value in app_entries.values():
                    if package is not None:
                        assert value == f"{package}.app:api", (
                            f"{file_path}: a src app declares '<package>.app:api'"
                        )
                    else:
                        assert value == f"{resolver_module}:application" or re.fullmatch(
                            r"[A-Za-z_]\w*\.app:api", value
                        ), (
                            f"{file_path}: installed apps use the flat loader value or '<package>.app:api'"
                        )
            if not wheel:
                continue
            if package is None:
                assert wheel["include"] == ["/*.py"], (
                    f"{file_path}: flat wheels ship every root module"
                )
                assert wheel["dev-mode-dirs"] == ["_stackemic_applications"], (
                    f"{file_path}: editable installs must keep the project root off sys.path"
                )
                sources = wheel["sources"]
                assert set(sources) == {""} and payload_pattern.match(str(sources[""])), (
                    f"{file_path}: flat wheel sources must map the root into the private payload"
                )
                flat_examples += 1
                continue
            src_examples += 1
    assert flat_examples >= 1, "Application docs must show the flat wheel mapping"
    assert src_examples >= 1, "Application docs must show the src wheel mapping"


def test_fastmcp_docs_define_generation_safe_reconnect_contract() -> None:
    root = Path(__file__).resolve().parents[4]
    checked_files = (
        root / "docs/user/05-composition/10-runtime-ownership.md",
        root / "docs/user/10-reference/14-adapter-outputs.md",
        root / "packages/adapters/fastmcp/README.md",
        root / "packages/stackemic/src/stackemic/runtime/application_service/README.md",
        root / ".docsdoc/templates/developer/02-extensions/03-fastmcp.mdx",
        root / ".docsdoc/templates/user/08-adapters/03-fastmcp.mdx",
        root / ".docsdoc/templates/user/05-composition/10-runtime-ownership.mdx",
        root / ".docsdoc/templates/user/04-basics/05-transport-context-and-errors.mdx",
        root / ".docsdoc/templates/user/09-operate/02-security.mdx",
        root / "docs/user/05-composition/10-runtime-ownership.md",
        root / "docs/user/04-basics/05-transport-context-and-errors.md",
        root / "docs/user/09-operate/02-security.md",
    )

    for file_path in checked_files:
        normalized = " ".join(file_path.read_text(encoding="utf-8").lower().split())
        assert "resolves a new runtime target only when the runtime refuses" in normalized
        assert "caller-supplied application credentials" in normalized
        assert "runtime-control token" in normalized
        assert "authentication contract changes" in normalized


def test_docs_cover_core_application_runtime_ownership() -> None:
    root = Path(__file__).resolve().parents[4]
    fastmcp_readme = (root / "packages/adapters/fastmcp/README.md").read_text(encoding="utf-8")
    runtime_readme = (root / "packages/stackemic/src/stackemic/runtime/README.md").read_text(
        encoding="utf-8"
    )
    runtime_architecture = (root / "docs/user/05-composition/10-runtime-ownership.md").read_text(
        encoding="utf-8"
    )

    assert "core application runtime" in fastmcp_readme
    assert "application lifecycle" in fastmcp_readme
    assert "application_service" in runtime_readme
    normalized_architecture = " ".join(runtime_architecture.split())
    assert "canonical file export of `app.py`" in normalized_architecture
    assert (
        "Runtime identity is `(OS account, app name, runtime profile)`" in normalized_architecture
    )
    assert "Workspace paths never participate in runtime-home selection" in normalized_architecture
    assert "There is no idle reconstruction cycle" in normalized_architecture
    assert (
        "every launcher with the same installed fingerprint reuses the running service"
        in normalized_architecture
    )
    # Installed-runtime observation facts moved to the runtime-tools page (T2).
    runtime_tools = " ".join(
        (root / "docs/user/09-operate/09-runtime-tools.md").read_text(encoding="utf-8").split()
    )
    assert "Readiness identifies the installed app and runtime" in runtime_tools
    assert "It never contains a workspace" in runtime_tools
    assert "fresh policy" in runtime_tools
    assert "cannot downgrade, kill, or operate against" in runtime_tools
    assert "pinned to the fingerprint" in runtime_tools
    assert "reaps abandoned leases" in runtime_tools
    runtime_adapters = (root / "docs/user/10-reference/14-adapter-outputs.md").read_text(
        encoding="utf-8"
    )
    assert "FastMCP does not own application lifecycle" in runtime_adapters


def test_docsdoc_user_facing_docs_require_direct_plugin_mcp_and_forbid_legacy_mcp_paths() -> None:
    root = Path(__file__).resolve().parents[4]
    docsdoc_root = root / ".docsdoc/templates/user"
    contents = "\n".join(
        path.read_text(encoding="utf-8")
        for pattern in ("*.md", "*.mdx")
        for path in docsdoc_root.rglob(pattern)
    )
    assert "self.ctx" in contents
    assert "self.plugins.mcp" in contents
    assert "self.plugins.mcp.workspaces" in contents
    assert "self.plugins.mcp.sessions" not in contents
    assert "self.ctx.mcp" not in contents
    assert "self.capabilities.mcp" not in contents
    assert "self.mcp" not in contents
    assert 'ExecutionRequest.state["capabilities"]["mcp"]' not in contents


def test_python_docs_cover_in_process_stack_calls_and_keep_http_explicit() -> None:
    root = Path(__file__).resolve().parents[4]
    python_client = (root / "docs/user/06-capabilities/12-python-client.md").read_text(
        encoding="utf-8"
    )
    session_template = (
        root / ".docsdoc/templates/user/04-basics/03-session-and-database.mdx"
    ).read_text(encoding="utf-8")

    assert "api.stack(User).post" in python_client
    assert "api.astack(User).post" in python_client
    assert "over_http" in python_client
    normalized_python_client = " ".join(python_client.split())
    assert "call the stack in process" in normalized_python_client
    assert "use the HTTP client against a running backend" in normalized_python_client
    assert "api.stack(User).post" in session_template
    assert "api.astack(User).post" in session_template
    normalized_session_template = " ".join(session_template.split())
    assert "does not make an HTTP request" in normalized_session_template


def test_docsdoc_user_facing_docs_cover_factory_artefacts() -> None:
    root = Path(__file__).resolve().parents[4]
    template = root / ".docsdoc/templates/user/05-composition/05-factories.mdx"
    text = template.read_text(encoding="utf-8")

    assert "class WorkspaceFactory(Factory):" in text
    assert "from stackemic import Artefact, BaseModel, Factory" in text
    assert "class Plugin(Artefact(BaseModel))" in text
    assert "Stackemic(" in text
    assert "refreshable=True" in text
    assert "app.factories.refresh(" in text
    assert "factory_refresh_failed" in text
    assert "exit code 70" in text
    assert "run it again" not in text
    assert "WorkspaceExtensionRegistry" not in text
    assert "factories=[WorkspaceFactory]" in text
    assert "WorkspaceFactory.Plugin.where(" in text
    assert "self.hotswaps.list()" in text
    assert "self.hotswaps.find(" in text
    assert "self.hotswaps.delete(" in text
    assert "self.hotswaps.import_factory(" in text
    assert "self.hotswaps.cleanup_expired()" in text
    assert "Product" not in text
    normalized_text = " ".join(text.split())
    assert "Orbit-producing factories cannot use the hotswap path at all." in normalized_text
    assert "## Orbits" not in text


def test_factories_readme_covers_artefacts_and_hotswap() -> None:
    root = Path(__file__).resolve().parents[4]
    readme = root / "packages/stackemic/src/stackemic/core/factories/README.md"
    text = readme.read_text(encoding="utf-8")

    assert "from stackemic.factory import Factory, Artefact" in text
    assert "class WorkbenchFactory(Factory" in text
    assert "hotswap=True" in text
    assert "class Command(Artefact(BaseModel))" in text
    assert "Command.where(slug=slug).run" in text
    assert "self.hotswaps.list()" in text
    assert "self.hotswaps.find(" in text
    assert "self.hotswaps.delete(" in text
    assert "factories=[WorkbenchFactory]" in text
    assert "Artefact(BaseModel)" in text
    assert "Product" not in text
    assert "Orbit" not in text


def test_docs_contract_dynamic_artefact_contract_is_documented() -> None:
    root = Path(__file__).resolve().parents[4]
    readme = root / "packages/stackemic/src/stackemic/core/factories/README.md"
    text = readme.read_text(encoding="utf-8")

    assert "dynamic(" in text
    assert "dynamic(path)" in text
    assert "table-less" in text
    assert "export" in text
    assert "WorkspacePlugins" in text
    assert "PluginRuntime.where" in text


def test_factory_public_surface_exports_dynamic() -> None:
    root = Path(__file__).resolve().parents[4]
    readme = root / "packages/stackemic/src/stackemic/factory/README.md"
    text = readme.read_text(encoding="utf-8")

    assert "Factory, Artefact, dynamic" in text


def test_stackemic_readme_mentions_dynamic_factory_contract() -> None:
    root = Path(__file__).resolve().parents[4]
    readme = root / "packages/stackemic/src/stackemic/README.md"
    text = readme.read_text(encoding="utf-8")

    assert "dynamic()" in text
    assert "factory" in text
    assert "Stackemic" in text


def test_architecture_covers_factory_artefact_dispatch() -> None:
    root = Path(__file__).resolve().parents[4]
    arch = root / "ARCHITECTURE.md"
    text = arch.read_text(encoding="utf-8")

    assert "Factory" in text
    assert "Artefact" in text
    assert "ArtefactClass.where(" in text
    assert "factories=[...]" in text
    assert "hotswap=True" in text
    assert re.search(r"\bProduct\b", text) is None
    assert "Packaged Orbits" in text


def test_factory_docs_use_orbits_without_stale_products() -> None:
    root = Path(__file__).resolve().parents[4]
    checked_files = (root / "packages/stackemic/src/stackemic/factory/README.md",)
    for file_path in checked_files:
        text = file_path.read_text(encoding="utf-8")
        assert "Product" not in text
        assert "class PluginOrbit(Orbit):" in text
        assert "factories=[PluginFactory]" in text


def test_orbit_docs_use_factory_native_composition() -> None:
    root = Path(__file__).resolve().parents[4]
    text = (root / ".docsdoc/templates/user/05-composition/05-orbits.mdx").read_text(
        encoding="utf-8"
    )

    assert "class ExtensionOrbit(Orbit):" in text
    assert "factories=[ExtensionCatalogFactory]" in text
    assert "orbits=[audit]" in text
    assert 'app.orbits["reporting"]' in text
    assert "Stackemic(..., orbits=[...])" in text
    assert "direct `Stackemic(orbits=[...])` API does not exist" not in text
    # Section subjects are pinned through their technical content (API names
    # and contracts), not through heading text: retitling a section must not
    # break the suite, but dropping its subject must.
    # Complete reporting extension example (generated Orbit + nested Factory).
    assert "class ReportingResourceFactory(Factory):" in text
    assert "self.ctx.orbits.reporting.status_service.status()" in text
    # Static Orbit declaration (Static vs Factory-discovered Orbits).
    assert "audit = Orbit(" in text
    # Orbit fields contract (slug rules; reserved namespace).
    assert "`orbits` is reserved" in text
    # Pre-bootstrap resolution constraint.
    assert "Factory.load()" in text
    # Runtime context addressing contract.
    assert "self.ctx.orbits.<slug>" in text
    # Bootstrap rejection surface.
    assert "FactoryExpansionError" in text
    # Assembled-composition introspection API.
    assert "app.orbit_manifest" in text
    # Ownership boundary: child applications, not Orbits.
    assert "Stackemic(..., apps=[...], apps_modes={...})" in text
    # Lifecycle limit: Orbit factories cannot hotswap.
    assert "hotswap=True" in text


def test_fastmcp_docs_do_not_reference_legacy_singleton_paths() -> None:
    root = Path(__file__).resolve().parents[4]
    checked_files = (
        root / "packages/adapters/fastmcp/README.md",
        root / "packages/stackemic/src/stackemic/runtime/README.md",
        root / "docs/user/10-reference/14-adapter-outputs.md",
    )
    for file_path in checked_files:
        contents = file_path.read_text(encoding="utf-8")
        assert "singleton_mcp" not in contents
        assert "LOCAL_SERVICE_HOME" not in contents
        assert "LOCAL_SERVICE_URL" not in contents
        assert "LOCAL_SERVICE_PORT" not in contents
        assert "~/.local_singleton_service" not in contents
        contents_lower = contents.lower()
        if "provenance mismatch" in contents_lower:
            assert "restart" not in contents_lower


def test_plugin_readme_authoring_examples_do_not_use_dataclass() -> None:
    root = Path(__file__).resolve().parents[4]
    plugins_readme = (root / "packages/plugins/README.md").read_text(encoding="utf-8")
    assert "@dataclass" not in plugins_readme


def test_client_export_has_no_legacy_payload_builders() -> None:
    root = Path(__file__).resolve().parents[4]
    export_dir = (
        root / "packages/stackemic/src/stackemic/runtime/codegen/artifacts/client_generation/export"
    )

    assert not (export_dir / "_legacy_payload_builders.py").exists()
    for py_file in export_dir.glob("*.py"):
        assert "_legacy_payload_builders" not in py_file.read_text(encoding="utf-8")


def test_canonical_runtime_docs_show_database_object_wiring() -> None:
    root = Path(__file__).resolve().parents[4]
    checked_files = (
        root / "docs/user/09-operate/06-bootstrap.md",
        root / "docs/user/02-tutorial/01-first-app.md",
        root / "docs/user/09-operate/01-testing.md",
        root / "docs/user/09-operate/04-migrations-and-recovery.md",
    )

    for file_path in checked_files:
        contents = file_path.read_text(encoding="utf-8")
        assert "from stackemic.databases import SQLite" in contents
        assert "database=SQLite" in contents or "database = SQLite(" in contents
        assert "session_factory=" not in contents


def test_vector_docs_and_examples_keep_lancedb_at_provider_boundary() -> None:
    root = Path(__file__).resolve().parents[4]
    vector_docs = (root / "docs/user/10-reference/15-vector-search.md").read_text(encoding="utf-8")
    testing_docs = (root / "docs/user/09-operate/01-testing.md").read_text(encoding="utf-8")
    example = (root / "examples/vector_search_lancedb.py").read_text(encoding="utf-8")
    combined = "\n".join((vector_docs, testing_docs, example))

    assert "from stackemic.adapters.lancedb import LanceDB" in combined
    assert "VectorModel" in combined
    assert "from stackemic.vectors import Embed, Key, Tenant, Vector, VectorModel" in example
    assert "Vectors.query" in combined
    assert ".fuzzy(" in vector_docs
    assert '__vector__["fts"]' in vector_docs
    assert '`__vector__["fts_field"]` metadata is not supported' in vector_docs
    assert "vectors=LanceDB(" in combined
    assert 'embeddings={"semantic":' in combined
    assert 'Embed[Literal["semantic"]]' in combined
    assert "\n    embedding=" not in combined
    assert "adapters=[LanceDB(" not in combined
    assert "__embedding__ =" not in combined
    assert "__sync__ =" not in combined
    assert "self.plugins." + "lancedb" not in vector_docs
    assert "from stackemic.schema import Integer, Mapped, String, mapped_column" in example
    assert "title: Mapped[str] = mapped_column" in example
    assert "body: Mapped[str] = mapped_column" in example
    assert "vector: Vector" in example
    assert "vector: Vector" in vector_docs
    assert "\n    vector: list[float]" not in example

    for contents in (vector_docs, testing_docs, example):
        assert "lancedb.connect(" not in contents
        assert "self.ctx.lancedb" not in contents
        assert 'self.ctx["lancedb"]' not in contents
        legacy_import = "from stackemic.plugins." + "lancedb import LanceDB"
        legacy_registration = "plugins=" + "[LanceDB("
        assert legacy_import not in contents
        assert legacy_registration not in contents


def test_embedded_columns_example_uses_the_embedded_surface() -> None:
    root = Path(__file__).resolve().parents[4]
    example = (root / "examples/embedded_columns_lancedb.py").read_text(encoding="utf-8")

    assert "from stackemic.vectors import Embedded" in example
    assert example.count("] = Embedded(") == 2
    assert "jobs={}" in example
    assert "vectors=LanceDB(" in example
    assert ".records()" in example
    assert "Vectors.add" not in example


def test_adapter_documentation_reference_contract() -> None:
    root = Path(__file__).resolve().parents[4]
    devtools = (root / ".docsdoc/templates/user/06-capabilities/13-developer-tools.mdx").read_text(
        encoding="utf-8"
    )
    outputs = (root / ".docsdoc/templates/user/10-reference/14-adapter-outputs.mdx").read_text(
        encoding="utf-8"
    )
    fastmcp = (root / ".docsdoc/templates/user/08-adapters/03-fastmcp.mdx").read_text(
        encoding="utf-8"
    )
    sdk = (root / ".docsdoc/templates/developer/02-extensions/02-sdk-reference.mdx").read_text(
        encoding="utf-8"
    )
    sdk_readme = (root / "packages/stackemic/src/stackemic/adapters/sdk/README.md").read_text(
        encoding="utf-8"
    )
    devtools_readme = (root / "packages/apps/devtools/README.md").read_text(encoding="utf-8")

    match = re.search(r'~~~json title="AdapterDocument v1"\n(.*?)\n~~~', fastmcp, re.DOTALL)
    assert match is not None
    document = json.loads(match.group(1))
    from stackemic.adapters.sdk import validate_adapter_documentation

    route_ids = {
        entity["route_id"] for entity in document["entities"] if entity["route_id"] is not None
    }
    validate_adapter_documentation(
        document,
        output_name="fastmcp",
        adapter_name="fastmcp",
        route_endpoint_ids={route_id: f"endpoint:{route_id}" for route_id in route_ids},
        plugin_ids=(),
    )
    assert document["version"] == 1
    assert document["catalog_scope"] == "managed"
    assert {surface["name"] for surface in document["surfaces"]} == {"support", "operations"}
    support_roles = {
        entity["kind"]
        for entity in document["entities"]
        if entity["surface_id"] == '["fastmcp","support"]'
        and entity["route_id"] == "route:Catalog.list"
    }
    assert {"mcp.tool", "mcp.prompt"} <= support_roles

    for text in (devtools, outputs):
        assert "AdapterDocumentationContribution" in text
        assert "route_endpoint_ids" in text
        assert "Topology V2" in text
        assert "DevtoolsViewV5" in text
        assert "ADAPTER_DOCUMENTATION_REFERENCE" in text
    assert all(f"**{label}**" in devtools for label in ("Explorer", "Adapters", "Plugins", "Graph"))
    assert "App graph JSON" not in devtools
    assert "endpoint.adapter_entity_ids" in devtools
    assert "native_contract" in sdk
    assert "docs/developer/02-extensions/02-sdk-reference.md" in sdk_readme
    assert "docs/user/06-capabilities/13-developer-tools.md" in devtools_readme
    assert (
        "npm add --save-dev @lunisticai/stackemic @lunisticai/stackemic-devtools" in devtools_readme
    )
