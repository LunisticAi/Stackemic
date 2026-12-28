from __future__ import annotations

import json
from pathlib import Path

from stackemic.tooling.analysis import (
    AnalyzerConfig,
    RepositoryAnalyzer,
)
from stackemic.tooling.analysis.metadata_resolver import MetadataResolveResult
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataModel,
    MetadataSnapshot,
    MetadataSource,
)


class _StaticResolver:
    def __init__(self, snapshot: MetadataSnapshot) -> None:
        self.snapshot = snapshot
        self.calls = 0

    def resolve(self) -> MetadataResolveResult:
        self.calls += 1
        return MetadataResolveResult(
            status="valid",
            diagnostics=(),
            metadata=self.snapshot,
            provenance="module",
        )


def _snapshot(
    *,
    module: str,
    model_name: str,
    metadata_module: str,
) -> MetadataSnapshot:
    return MetadataSnapshot(
        config={},
        models={
            f"{module}:{model_name}": MetadataModel(
                name=model_name,
                module=module,
                tablename=model_name.lower(),
                route_base=model_name.lower(),
            )
        },
        routes=(),
        stacks={},
        source=MetadataSource(module=metadata_module, symbol="app"),
        artifacts=MetadataArtifacts(),
    )


def _write_model(path: Path, model_name: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        (
            "from stackemic import BaseModel, Stack\n\n"
            f"class {model_name}(Stack(BaseModel)):\n"
            "    pass\n"
        ),
        encoding="utf-8",
    )


def test_repository_analyzer_partitions_host_and_plugin_owned_orbit_metadata(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "linked-worktree"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: /tmp/common/worktrees/linked\n", encoding="utf-8")
    host_source = worktree / "host.py"
    plugin_root = worktree / ".workbench" / "plugins" / "planner"
    plugin_source = plugin_root / "models.py"
    _write_model(host_source, "Host")
    _write_model(plugin_source, "PluginRun")
    (plugin_root / "plugin.json").write_text(
        json.dumps(
            {
                "name": "planner",
                "stackemic_orbit": {
                    "module": "planner.app",
                    "symbol": "orbit",
                },
            }
        ),
        encoding="utf-8",
    )

    resolvers: dict[Path, _StaticResolver] = {}

    def resolver_factory(config: AnalyzerConfig) -> _StaticResolver:
        model_name = "PluginRun" if config.project_root == plugin_root else "Host"
        module = "models" if config.project_root == plugin_root else "host"
        resolver = _StaticResolver(
            _snapshot(
                module=module,
                model_name=model_name,
                metadata_module=config.metadata_module or "",
            )
        )
        resolvers[config.project_root] = resolver
        return resolver

    analyzer = RepositoryAnalyzer(
        AnalyzerConfig(
            project_root=tmp_path / "outer-codex-cwd",
            metadata_module="host.app",
        ),
        resolver_factory=resolver_factory,
    )

    batch = analyzer.analyze_files((host_source, plugin_source))

    assert set(resolvers) == {worktree.resolve(), plugin_root.resolve()}
    assert resolvers[worktree.resolve()].calls == 1
    assert resolvers[plugin_root.resolve()].calls == 1
    assert batch.analysis_for(host_source).metadata.source.module == "host.app"
    assert batch.analysis_for(plugin_source).metadata.source.module == "planner.app"
    plugin_config = analyzer.application_for(plugin_source).config
    assert plugin_config.metadata_module == "planner.app"
    assert plugin_config.metadata_symbol == "orbit"
    assert not any(
        diagnostic.code
        in {
            "STACKEMIC_METADATA_MODEL_MISSING",
            "STACKEMIC_METADATA_MODEL_MISSING_FROM_SOURCE",
            "STACKEMIC_ROUTE_MISSING_IN_METADATA",
            "STACKEMIC_ROUTE_MISSING_IN_SOURCE",
        }
        for diagnostic in batch.diagnostics
    )


def test_repository_clear_invalidates_cached_metadata(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    (worktree / ".git").mkdir()
    source = worktree / "host.py"
    _write_model(source, "Host")
    resolver = _StaticResolver(
        _snapshot(module="host", model_name="Host", metadata_module="host.app")
    )
    analyzer = RepositoryAnalyzer(
        AnalyzerConfig(project_root=worktree, metadata_module="host.app"),
        resolver_factory=lambda _config: resolver,
    )

    analyzer.analyze_file(source)
    analyzer.analyze_file(source)
    assert resolver.calls == 1

    analyzer.clear()
    analyzer.analyze_file(source)
    assert resolver.calls == 2


def test_invalid_plugin_owned_orbit_manifest_fails_without_host_metadata_fallback(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "worktree"
    plugin_root = worktree / "plugin"
    plugin_source = plugin_root / "models.py"
    worktree.mkdir()
    (worktree / ".git").mkdir()
    _write_model(plugin_source, "PluginRun")
    (plugin_root / "plugin.json").write_text(
        json.dumps({"stackemic_orbit": "missing-symbol-separator"}),
        encoding="utf-8",
    )

    analyzer = RepositoryAnalyzer(AnalyzerConfig(project_root=worktree, metadata_module="host.app"))
    result = analyzer.analyze_file(plugin_source)
    codes = [diagnostic.code for diagnostic in result.diagnostics]

    assert codes.count("STACKEMIC_APPLICATION_MANIFEST_INVALID") == 1
    assert "STACKEMIC_METADATA_MODEL_MISSING" not in codes
    assert "STACKEMIC_ROUTE_MISSING_IN_METADATA" not in codes


def test_plugin_owned_orbit_uses_nearest_manifest_and_src_import_root(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "worktree"
    plugin_root = worktree / "plugin"
    nested_source = plugin_root / "src" / "plugin" / "models.py"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: /tmp/git/worktrees/plugin\n", encoding="utf-8")
    _write_model(nested_source, "PluginRun")
    (plugin_root / "plugin.json").write_text(
        json.dumps(
            {
                "stackemic_orbit": {
                    "module": "plugin.app",
                    "symbol": "orbit",
                }
            }
        ),
        encoding="utf-8",
    )

    application = RepositoryAnalyzer(
        AnalyzerConfig(project_root=worktree, metadata_module="host.app")
    ).application_for(nested_source)

    assert application.root == plugin_root.resolve()
    assert application.worktree_root == worktree.resolve()
    assert application.config.metadata_module == "plugin.app"
    assert application.config.metadata_symbol == "orbit"
    assert application.config.metadata_import_paths == ((plugin_root / "src").as_posix(),)


def test_plugin_owned_orbit_uses_explicit_import_paths_for_module_identity(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "worktree"
    plugin_root = worktree / "plugin"
    nested_source = plugin_root / "python" / "plugin_pkg" / "models.py"
    worktree.mkdir()
    (worktree / ".git").mkdir()
    _write_model(nested_source, "PluginRun")
    (plugin_root / "plugin.json").write_text(
        json.dumps(
            {
                "stackemic_orbit": {
                    "module": "plugin_pkg.app",
                    "symbol": "orbit",
                    "import_paths": ["python"],
                }
            }
        ),
        encoding="utf-8",
    )

    analyzer = RepositoryAnalyzer(AnalyzerConfig(project_root=worktree, metadata_module="host.app"))
    application = analyzer.application_for(nested_source)

    assert application.config.metadata_import_paths == (
        (plugin_root / "python").resolve().as_posix(),
    )
    result = analyzer.analyze_file(nested_source)
    assert result.document.models[0].module == "plugin_pkg.models"


def test_plugin_owned_orbit_rejects_unknown_manifest_keys(tmp_path: Path) -> None:
    worktree = tmp_path / "worktree"
    plugin_root = worktree / "plugin"
    source = plugin_root / "models.py"
    worktree.mkdir()
    (worktree / ".git").mkdir()
    _write_model(source, "PluginRun")
    (plugin_root / "plugin.json").write_text(
        json.dumps(
            {
                "stackemic_orbit": {
                    "module": "plugin.app",
                    "unknown_path": "src",
                }
            }
        ),
        encoding="utf-8",
    )

    result = RepositoryAnalyzer(AnalyzerConfig(project_root=worktree)).analyze_file(source)

    diagnostic = next(
        diagnostic
        for diagnostic in result.diagnostics
        if diagnostic.code == "STACKEMIC_APPLICATION_MANIFEST_INVALID"
    )
    assert "unsupported keys: unknown_path" in diagnostic.message


def test_nearest_python_project_owns_files_inside_a_monorepo(
    tmp_path: Path,
) -> None:
    worktree = tmp_path / "worktree"
    package_root = worktree / "packages" / "service"
    source = package_root / "src" / "service" / "models.py"
    worktree.mkdir()
    (worktree / ".git").mkdir()
    (package_root / "pyproject.toml").parent.mkdir(parents=True)
    (package_root / "pyproject.toml").write_text(
        ('[tool.setuptools.packages.find]\nwhere = ["src"]\n'),
        encoding="utf-8",
    )
    _write_model(source, "Service")

    application = RepositoryAnalyzer(
        AnalyzerConfig(
            project_root=worktree,
            metadata_module="service.app",
        )
    ).application_for(source)

    assert application.root == package_root.resolve()
    assert application.worktree_root == worktree.resolve()
    assert application.identity == package_root.resolve().as_posix()
    assert application.config.project_root == package_root.resolve()
