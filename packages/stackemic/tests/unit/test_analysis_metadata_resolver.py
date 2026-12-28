import json
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.runtime.codegen.catalog import cache as catalog_cache
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.codegen.catalog.runtime_project import (
    build_runtime_project_ref,
)
from stackemic.tooling import trust as trust_store
from stackemic.tooling.analysis import AnalyzerConfig, RepositoryAnalyzer
from stackemic.tooling.analysis.metadata_resolver import MetadataResolver


def _python_project_source(root: Path) -> Path:
    (root / "pyproject.toml").write_text(
        '[project]\nname = "shop"\nversion = "0.0.0"\n', encoding="utf-8"
    )
    source = root / "shop" / "main.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    # Graph problems appear on the `Stackemic(...)` call of a file.
    source.write_text(
        'from stackemic import Stackemic\n\napp = Stackemic("shop")\n', encoding="utf-8"
    )
    return source


def _record_worker_starts(monkeypatch) -> list[list[str]]:
    starts: list[list[str]] = []

    def refuse_to_start(cmd, **_kwargs):
        starts.append(list(cmd))
        raise OSError("worker start stopped by test")

    monkeypatch.setattr(subprocess, "run", refuse_to_start)
    return starts


def test_an_untrusted_workspace_never_runs_the_worker(tmp_path, monkeypatch) -> None:
    source = _python_project_source(tmp_path)
    trust_store.untrust(tmp_path)
    starts = _record_worker_starts(monkeypatch)
    analyzer = RepositoryAnalyzer(
        AnalyzerConfig(project_root=tmp_path, metadata_module="shop.metadata")
    )

    analysis = analyzer.analyze_file(source)

    assert starts == []
    assert "STACKEMIC_METADATA_WORKSPACE_UNTRUSTED" in {
        diagnostic.code for diagnostic in analysis.diagnostics
    }


def test_a_trusted_workspace_runs_the_worker(tmp_path, monkeypatch) -> None:
    source = _python_project_source(tmp_path)
    starts = _record_worker_starts(monkeypatch)
    analyzer = RepositoryAnalyzer(
        AnalyzerConfig(project_root=tmp_path, metadata_module="shop.metadata")
    )

    analysis = analyzer.analyze_file(source)

    assert len(starts) == 1
    assert "STACKEMIC_METADATA_WORKSPACE_UNTRUSTED" not in {
        diagnostic.code for diagnostic in analysis.diagnostics
    }


def _strict_artifact(
    project_root: Path,
    *,
    app_name: str = "app",
    application_id: str | None = None,
) -> dict[str, Any]:
    project_ref = build_runtime_project_ref(app_name, project_root)
    return {
        "version": 3,
        "generated_at": "2026-06-04T00:00:00Z",
        "application": {
            "id": application_id or project_ref.key,
            "root": str(project_root.resolve()),
        },
        "applications": {},
        "base_url": "/",
        "schemas": {},
        "endpoints": {
            "endpoint_7fd912": {
                "id": "endpoint_7fd912",
                "method": "GET",
                "path": "/users",
                "summary": None,
                "description": None,
                "tags": [],
                "path_params": [],
                "query_params": [],
                "path_param_schemas": {},
                "query_param_schemas": {},
                "request_required": False,
                "request_schema": None,
                "response_schema": {"type": "array"},
                "response_transport": "json",
                "stream_item_schema": None,
                "success_status": "200",
                "options": {"stream": False},
                "error_contract": {},
                "related_methods": [
                    {
                        "model_id": "pkg.models:User",
                        "model_name": "User",
                        "export_name": "UserStack",
                        "method_name": "list",
                        "init_schema": None,
                        "result_schema": {"type": "array"},
                    }
                ],
            }
        },
        "exports": {"UserStack": "pkg.models:User"},
        "models": {
            "pkg.models:User": {
                "name": "User",
                "module": "pkg.models",
                "table_name": "users",
                "fields": [],
                "enums": {},
                "indexes": [],
                "routes": {
                    "list": {
                        "http_method": "GET",
                        "route": "",
                        "path": "/users",
                    }
                },
            }
        },
        "stacks": {
            "pkg.models:User": {
                "export_name": "UserStack",
                "model_name": "User",
                "module": "pkg.models",
                "primary_model_id": "pkg.models:User",
                "model_ids": ["pkg.models:User"],
                "constellation_ids": [],
                "surface_ids": [],
                "endpoint_ids": ["endpoint_7fd912"],
                "methods": {
                    "list": {
                        "endpoint_id": "endpoint_7fd912",
                        "http_method": "GET",
                        "path": "/users",
                        "path_params": [],
                        "query_params": [],
                        "has_body": False,
                    }
                },
            }
        },
        "devtools_view": {"version": 5},
    }


def test_metadata_resolver_success() -> None:
    with tempfile.TemporaryDirectory() as root:
        module_path = Path(root) / "appmod.py"
        module_path.write_text(
            "class _Config:\n"
            "    def to_dict(self):\n"
            "        return {\n"
            '            "models": {\n'
            '                "User": {\n'
            '                    "name": "User",\n'
            '                    "tablename": "users",\n'
            '                    "route_base": "users",\n'
            '                    "fields": [],\n'
            '                    "enums": {},\n'
            '                    "indexes": [],\n'
            "                }\n"
            "            },\n"
            '            "routes": [],\n'
            '            "stacks": {},\n'
            "        }\n"
            "\n"
            "class App:\n"
            "    config = _Config()\n",
            encoding="utf-8",
        )
        old_path = sys.path.copy()
        sys.path.insert(0, root)
        try:
            cfg = AnalyzerConfig(
                project_root=Path(root),
                metadata_module="appmod",
                metadata_symbol="App",
            )
            original_run = subprocess.run
            subprocess.run = lambda *args, **kwargs: SimpleNamespace(  # type: ignore[assignment]
                stdout=json.dumps(
                    {
                        "status": "ok",
                        "application": {
                            "id": "runtime-app",
                            "root": str(Path(root).resolve()),
                        },
                        "config": {
                            "models": {
                                "appmod:User": {
                                    "name": "User",
                                    "module": "appmod",
                                    "tablename": "users",
                                    "route_base": "users",
                                    "fields": [],
                                    "enums": {},
                                    "indexes": [],
                                }
                            },
                            "routes": [],
                            "stacks": {},
                        },
                        "artifacts": {
                            "router": {},
                            "models": {},
                            "openapi": {},
                            "stacks": {},
                            "runtime_topology": {},
                            "client": {},
                        },
                    }
                ),
                returncode=0,
            )
            try:
                result = MetadataResolver(cfg).resolve()
            finally:
                subprocess.run = original_run  # type: ignore[assignment]
            assert result.metadata is not None
            assert result.diagnostics == ()
            assert result.status == "valid"
            assert result.provenance == "module"
            assert "appmod:User" in result.metadata.models
        finally:
            sys.path = old_path


def test_metadata_resolver_missing_source() -> None:
    cfg = AnalyzerConfig(project_root=Path("/tmp"), metadata_module=None)
    result = MetadataResolver(cfg).resolve()
    assert result.status == "unavailable"
    assert result.provenance == "none"
    assert any(diag.code == "STACKEMIC_METADATA_SOURCE_MISSING" for diag in result.diagnostics)
    assert result.metadata is None


def test_metadata_resolver_prefers_artifacts_without_module_config(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()
    cfg = AnalyzerConfig(
        project_root=tmp_path,
        metadata_artifacts_path=artifact_root,
    )

    def fake_artifacts(_cache_dir: Path) -> dict[str, Any]:
        payload = _strict_artifact(tmp_path)
        payload["models"]["stackemic.core.models.base:BaseModel"] = {
            "module": "stackemic.core.models.base",
            "name": "BaseModel",
            "fields": [],
            "enums": {},
            "indexes": [],
        }
        return payload

    monkeypatch.setattr(
        "stackemic.tooling.analysis.metadata_resolver.loadArtifacts", fake_artifacts
    )
    result = MetadataResolver(cfg).resolve()
    assert result.status == "valid"
    assert result.diagnostics == ()
    assert result.metadata is not None
    assert result.metadata.models["pkg.models:User"].name == "User"
    assert result.metadata.models["stackemic.core.models.base:BaseModel"].tablename is None
    assert result.metadata.artifacts.devtools_view["version"] == 5


def test_metadata_resolver_accepts_artifacts_path_as_directory(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as root:
        artifact_root = Path(root) / "artifacts"
        artifact_root.mkdir(parents=True)
        payload = _strict_artifact(Path(root))
        (artifact_root / "stackemic.artifacts.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )

        cfg = AnalyzerConfig(
            project_root=Path(root), metadata_module=None, metadata_artifacts_path=artifact_root
        )
        result = MetadataResolver(cfg).resolve()

        assert result.metadata is not None
        assert result.metadata.models["pkg.models:User"].name == "User"
        assert result.metadata.artifacts.devtools_view["version"] == 5
        assert result.diagnostics == ()
        assert result.status == "valid"
        assert result.provenance == "artifact"
        assert "generated_at" not in type(result).__dataclass_fields__


def test_explicit_cache_lookup_uses_artifact_identity_not_python_symbol(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    artifact = _strict_artifact(tmp_path, app_name="catalog")
    cache_dir = get_project_cache_dir_by_key(artifact["application"]["id"])
    (cache_dir / "stackemic.artifacts.json").write_text(
        json.dumps(artifact),
        encoding="utf-8",
    )

    result = MetadataResolver(
        AnalyzerConfig(
            project_root=tmp_path,
            application_id=artifact["application"]["id"],
            metadata_symbol="api",
        )
    ).resolve()

    assert result.status == "valid"
    assert result.metadata is not None
    assert result.metadata.application_id == artifact["application"]["id"]


def test_explicit_application_id_selects_exact_same_root_artifact(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    for application_id in ("first", "second"):
        cache_dir = get_project_cache_dir_by_key(application_id)
        (cache_dir / "stackemic.artifacts.json").write_text(
            json.dumps(
                _strict_artifact(
                    tmp_path,
                    application_id=application_id,
                )
            ),
            encoding="utf-8",
        )

    result = MetadataResolver(
        AnalyzerConfig(
            project_root=tmp_path,
            application_id="second",
        )
    ).resolve()

    assert result.status == "valid"
    assert result.metadata is not None
    assert result.metadata.application_id == "second"


def test_implicit_cache_lookup_does_not_enumerate_global_artifacts(
    tmp_path: Path,
    monkeypatch,
) -> None:
    enumerations = 0

    def enumerate_global_cache() -> tuple[Path, ...]:
        nonlocal enumerations
        enumerations += 1
        return ()

    monkeypatch.setattr(
        catalog_cache,
        "existing_project_cache_dirs",
        enumerate_global_cache,
    )
    monkeypatch.setenv("STACKEMIC_CACHE_DIR", str(tmp_path / "cache"))
    for application_id in ("first", "second"):
        cache_dir = get_project_cache_dir_by_key(application_id)
        (cache_dir / "stackemic.artifacts.json").write_text(
            json.dumps(
                _strict_artifact(
                    tmp_path,
                    application_id=application_id,
                )
            ),
            encoding="utf-8",
        )

    result = MetadataResolver(
        AnalyzerConfig(project_root=tmp_path),
    ).resolve()

    assert result.status == "unavailable"
    assert result.metadata is None
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        "STACKEMIC_METADATA_SOURCE_MISSING"
    ]
    assert enumerations == 0


def test_module_worker_uses_runtime_identity_and_discovered_src_root(
    tmp_path: Path,
) -> None:
    source_root = tmp_path / "src"
    module_path = source_root / "demo" / "app.py"
    module_path.parent.mkdir(parents=True)
    (module_path.parent / "__init__.py").write_text("", encoding="utf-8")
    module_path.write_text(
        (
            "from pathlib import Path\n"
            "from stackemic.core.identity.project import RuntimeProjectRef\n\n"
            "class Config:\n"
            "    def to_dict(self):\n"
            "        return {\n"
            '            "models": {\n'
            '                "demo.app:User": {\n'
            '                    "name": "User",\n'
            '                    "module": "demo.app",\n'
            '                    "tablename": "users",\n'
            '                    "route_base": "users",\n'
            '                    "fields": [],\n'
            '                    "enums": {},\n'
            '                    "indexes": [],\n'
            "                }\n"
            "            },\n"
            '            "routes": [],\n'
            '            "stacks": {},\n'
            "        }\n\n"
            "class Runtime:\n"
            "    config = Config()\n\n"
            "api = Runtime()\n"
            "api.runtime_project_ref = RuntimeProjectRef(\n"
            '    key="actual-runtime-key",\n'
            "    project_root=Path(__file__).parents[2],\n"
            ")\n"
        ),
        encoding="utf-8",
    )

    result = MetadataResolver(
        AnalyzerConfig(
            project_root=tmp_path,
            metadata_module="demo.app",
            metadata_symbol="api",
        )
    ).resolve()

    assert result.status == "valid"
    assert result.metadata is not None
    assert result.metadata.application_id == "actual-runtime-key"
    assert result.metadata.application_root == tmp_path.resolve()
    assert "demo.app:User" in result.metadata.models


def test_metadata_resolver_uses_worker_error_codes(monkeypatch) -> None:
    cfg = AnalyzerConfig(project_root=Path("/tmp"), metadata_module="appmod", metadata_symbol="App")

    class DummyProcess:
        returncode = 0
        stderr = ""
        stdout = '{"status":"failed","code":"STACKEMIC_METADATA_SYMBOL_MISSING","error":"missing"}'

    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: DummyProcess())
    result = MetadataResolver(cfg).resolve()
    assert result.status == "invalid"
    assert any(diag.code == "STACKEMIC_METADATA_SYMBOL_MISSING" for diag in result.diagnostics)
    assert result.metadata is None


def test_metadata_resolver_reports_import_failures(monkeypatch) -> None:
    cfg = AnalyzerConfig(project_root=Path("/tmp"), metadata_module="appmod", metadata_symbol="App")

    class DummyProcess:
        returncode = 0
        stderr = ""
        stdout = '{"status":"failed","code":"STACKEMIC_METADATA_IMPORT_FAILED","error":"boom"}'

    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kwargs: DummyProcess())
    result = MetadataResolver(cfg).resolve()
    assert result.status == "invalid"
    assert any(diag.code == "STACKEMIC_METADATA_IMPORT_FAILED" for diag in result.diagnostics)
    assert result.metadata is None


@pytest.mark.parametrize(
    ("error", "names_the_environment"),
    [
        ("ModuleNotFoundError: No module named 'payments'", True),
        ("ValueError: SHOP_DATABASE_URL is not set.", False),
    ],
)
def test_import_failure_advises_an_install_only_for_an_import_error(
    monkeypatch, error: str, names_the_environment: bool
) -> None:
    cfg = AnalyzerConfig(project_root=Path("/tmp"), metadata_module="appmod", metadata_symbol="App")
    stdout = json.dumps(
        {"status": "failed", "code": "STACKEMIC_METADATA_IMPORT_FAILED", "error": error}
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: SimpleNamespace(returncode=0, stderr="", stdout=stdout),
    )

    (diagnostic,) = MetadataResolver(cfg).resolve().diagnostics

    assert error.rstrip(".") in diagnostic.message
    assert ("install the missing dependency" in diagnostic.message) is names_the_environment


def test_metadata_resolver_reports_worker_timeout_as_unavailable(monkeypatch) -> None:
    cfg = AnalyzerConfig(
        project_root=Path("/tmp"),
        metadata_module="appmod",
        metadata_symbol="App",
        metadata_timeout_ms=250,
    )
    captured: dict[str, object] = {}

    def raise_timeout(*args, **kwargs):
        captured["command"] = args[0]
        captured["timeout"] = kwargs["timeout"]
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", raise_timeout)

    result = MetadataResolver(cfg).resolve()

    assert result.status == "unavailable"
    assert result.metadata is None
    assert result.provenance == "module"
    assert [diagnostic.code for diagnostic in result.diagnostics] == ["STACKEMIC_METADATA_TIMEOUT"]
    assert result.diagnostics[0].severity == "warning"
    assert captured["timeout"] == 0.25
    assert "--timeout-ms" not in captured["command"]


def test_metadata_resolver_reports_worker_start_failure_as_unavailable(monkeypatch) -> None:
    cfg = AnalyzerConfig(project_root=Path("/tmp"), metadata_module="appmod")

    def raise_os_error(*_args, **_kwargs):
        raise OSError("worker could not start")

    monkeypatch.setattr(subprocess, "run", raise_os_error)

    result = MetadataResolver(cfg).resolve()

    assert result.status == "unavailable"
    assert result.metadata is None
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        "STACKEMIC_METADATA_WORKER_UNAVAILABLE"
    ]
    assert result.diagnostics[0].severity == "warning"
    assert "worker could not start" in result.diagnostics[0].message


def test_metadata_resolver_rejects_file_artifacts_path() -> None:
    with tempfile.TemporaryDirectory() as root:
        artifact_file = Path(root) / "stackemic.artifacts.json"
        artifact_file.write_text('{"models": {}}', encoding="utf-8")
        cfg = AnalyzerConfig(
            project_root=Path(root), metadata_module=None, metadata_artifacts_path=artifact_file
        )
        result = MetadataResolver(cfg).resolve()
        assert result.metadata is None
        assert any(
            diag.code == "STACKEMIC_METADATA_ARTIFACT_INVALID" for diag in result.diagnostics
        )


def test_metadata_resolver_collapses_invalid_snapshot_diagnostics(
    monkeypatch,
) -> None:
    cfg = AnalyzerConfig(
        project_root=Path("/tmp"),
        metadata_module="appmod",
        metadata_symbol="App",
    )

    class DummyProcess:
        returncode = 0
        stderr = ""
        stdout = (
            '{"status":"ok","application":{"id":"runtime-app","root":"/tmp"},'
            '"config":{"models":{"Broken":7},'
            '"routes":"invalid","stacks":[]},'
            '"artifacts":{}}'
        )

    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: DummyProcess())

    result = MetadataResolver(cfg).resolve()

    assert result.status == "invalid"
    assert result.metadata is None
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        "STACKEMIC_METADATA_CONFIG_INVALID"
    ]


def test_metadata_resolver_invalid_config_from_worker(monkeypatch) -> None:
    cfg = AnalyzerConfig(project_root=Path("/tmp"), metadata_module="appmod", metadata_symbol="App")

    class DummyProcess:
        returncode = 0
        stderr = ""
        stdout = '{"status":"failed","code":"STACKEMIC_METADATA_CONFIG_INVALID","error":"invalid"}'

    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: DummyProcess())
    result = MetadataResolver(cfg).resolve()
    assert any(diag.code == "STACKEMIC_METADATA_CONFIG_INVALID" for diag in result.diagnostics)
    assert result.metadata is None


def test_metadata_resolver_import_paths_are_not_used_as_executable(monkeypatch) -> None:
    cfg = AnalyzerConfig(
        project_root=Path("/tmp"),
        metadata_module="appmod",
        metadata_symbol="App",
        metadata_import_paths=("/custom/path", "/another/path"),
    )
    captured: dict[str, object] = {}

    class DummyProcess:
        returncode = 0
        stderr = ""
        stdout = '{"status":"failed","code":"STACKEMIC_METADATA_SOURCE_MISSING","error":"missing"}'

    def fake_run(*args, **kwargs):
        captured["cmd"] = args[0]
        captured["env"] = kwargs["env"]
        return DummyProcess()

    monkeypatch.setattr(subprocess, "run", fake_run)
    MetadataResolver(cfg).resolve()
    assert captured["cmd"][:3] == [
        sys.executable,
        "-m",
        "stackemic.tooling.analysis.metadata_worker",
    ]
    assert "/custom/path" in captured["env"]["PYTHONPATH"]
    assert "/another/path" in captured["env"]["PYTHONPATH"]


def test_explicit_artifact_path_reports_permission_denied(
    tmp_path: Path,
    monkeypatch,
) -> None:
    artifacts_path = tmp_path / "private-artifacts"
    original_exists = Path.exists

    def denied_exists(path: Path) -> bool:
        if path == artifacts_path:
            raise PermissionError("denied")
        return original_exists(path)

    monkeypatch.setattr(Path, "exists", denied_exists)
    result = MetadataResolver(
        AnalyzerConfig(
            project_root=tmp_path,
            metadata_artifacts_path=artifacts_path,
        )
    ).resolve()

    assert result.status == "invalid"
    assert result.metadata is None
    assert [diagnostic.code for diagnostic in result.diagnostics] == [
        "STACKEMIC_METADATA_ARTIFACT_INVALID"
    ]
    assert "denied" in result.diagnostics[0].message
