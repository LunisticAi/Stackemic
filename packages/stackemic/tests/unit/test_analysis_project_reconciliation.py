from __future__ import annotations

import json
from pathlib import Path

from stackemic import GET, POST, BaseModel, Stack
from stackemic.runtime.codegen.artifacts.client_generation.export.catalog_build import (
    build_model_catalog,
    build_stack_catalog,
)
from stackemic.runtime.codegen.artifacts.client_generation.export.emit_json import (
    emit_json_for_stack,
)
from stackemic.runtime.codegen.artifacts.client_generation.export.openapi_build import (
    build_openapi,
)
from stackemic.runtime.codegen.artifacts.client_generation.generator import (
    ClientGenerationOptions,
    generate_typescript,
)
from stackemic.tooling.analysis import AnalyzerConfig, ProjectAnalyzer
from stackemic.tooling.analysis.analysis_rules import run_all_rules
from stackemic.tooling.analysis.metadata_resolver import MetadataResolveResult
from stackemic.tooling.analysis.metadata_types import (
    MetadataArtifacts,
    MetadataDiagnostic,
    MetadataField,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataSource,
    MetadataStack,
    metadata_snapshot_from_artifact_v3,
)
from stackemic.tooling.analysis.reconciler import reconcile_source_metadata
from stackemic.tooling.analysis.source_index import index_source


class AnalyzerRouteSurface(BaseModel):
    __route__ = "generation"

    @POST("dispatch")
    def dispatch(self) -> dict[str, bool]:
        return {"ok": True}

    @GET("")
    def root(self) -> dict[str, bool]:
        return {"ok": True}

    @GET()
    def status(self) -> dict[str, bool]:
        return {"ok": True}


class _StaticResolver:
    def __init__(
        self,
        snapshot: MetadataSnapshot | None,
        *,
        status: str = "valid",
        diagnostics: tuple[MetadataDiagnostic, ...] = (),
        provenance: str = "module",
    ) -> None:
        self.result = MetadataResolveResult(
            status=status,
            diagnostics=diagnostics,
            metadata=snapshot,
            provenance=provenance,
        )
        self.calls = 0

    def resolve(self) -> MetadataResolveResult:
        self.calls += 1
        return self.result


def _snapshot(*, application_root: Path | None = None) -> MetadataSnapshot:
    return MetadataSnapshot(
        config={},
        models={
            "runs.models:RunRecord": MetadataModel(
                name="RunRecord",
                module="runs.models",
                tablename="run_records",
                route_base="run-records",
            ),
            "runs.stack:Runs": MetadataModel(
                name="Runs",
                module="runs.stack",
                tablename="runs",
                route_base="runs",
            ),
            "reviews.models:ReviewDecision": MetadataModel(
                name="ReviewDecision",
                module="reviews.models",
                tablename="review_decisions",
                route_base="review-decisions",
            ),
            "reviews.stack:Reviews": MetadataModel(
                name="Reviews",
                module="reviews.stack",
                tablename="reviews",
                route_base="reviews",
            ),
        },
        routes=(
            MetadataRoute(
                id="Runs:GET:/runs/{run_id}",
                owner="Runs",
                path="/runs/{run_id}",
                http_method="GET",
                method_name="show",
                authored_route="runs/{run_id}",
                owner_id="runs.stack:Runs",
            ),
            MetadataRoute(
                id="Reviews:POST:/reviews/{run_id}",
                owner="Reviews",
                path="/reviews/{run_id}",
                http_method="POST",
                method_name="update",
                authored_route="reviews/{run_id}",
                owner_id="reviews.stack:Reviews",
            ),
        ),
        stacks={
            "Runs": MetadataStack(
                name="Runs",
                primary="runs.models:RunRecord",
            ),
            "Reviews": MetadataStack(
                name="Reviews",
                primary="reviews.models:ReviewDecision",
            ),
        },
        source=MetadataSource(module="app", symbol="app"),
        artifacts=MetadataArtifacts(),
        application_root=application_root,
    )


def _write_application(root: Path) -> tuple[Path, Path]:
    runs = root / "runs"
    reviews = root / "reviews"
    runs.mkdir()
    reviews.mkdir()
    (runs / "__init__.py").write_text("", encoding="utf-8")
    (reviews / "__init__.py").write_text("", encoding="utf-8")
    (runs / "models.py").write_text(
        "from stackemic import BaseModel\n\nclass RunRecord(BaseModel):\n    run_id: str\n",
        encoding="utf-8",
    )
    (reviews / "models.py").write_text(
        "from stackemic import BaseModel\n\nclass ReviewDecision(BaseModel):\n    run_id: str\n",
        encoding="utf-8",
    )
    runs_stack = runs / "stack.py"
    reviews_stack = reviews / "stack.py"
    runs_stack.write_text(
        """from stackemic import GET, Stack
from .models import RunRecord as ImportedRunRecord

class Runs(Stack(ImportedRunRecord)):
    @GET("/runs/{run_id}")
    async def show(self, run_id: str):
        return run_id
""",
        encoding="utf-8",
    )
    reviews_stack.write_text(
        """from stackemic import POST, Stack
from .models import ReviewDecision

class Reviews(Stack(ReviewDecision)):
    @POST("/reviews/{run_id}")
    async def update(self, run_id: str):
        return run_id
""",
        encoding="utf-8",
    )
    (root / "app.py").write_text(
        """from stackemic import Orbit
from reviews.stack import Reviews
from runs.stack import Runs

app = Orbit(Runs, Reviews)
""",
        encoding="utf-8",
    )
    return runs_stack, reviews_stack


def test_generated_artifact_routes_reconcile_with_authored_application_paths(
    tmp_path: Path,
) -> None:
    config = Stack(AnalyzerRouteSurface).get_config(prefix="/api")
    openapi = build_openapi(
        Stack,
        [AnalyzerRouteSurface],
        base_url="/api",
        config_graph=config,
    )
    router = emit_json_for_stack(Stack, [AnalyzerRouteSurface], base_url="/api")
    catalog = build_model_catalog(
        Stack,
        [AnalyzerRouteSurface],
        base_url="/api",
        openapi=openapi,
        router=router,
    )
    summary = generate_typescript(
        {
            "application": {
                "id": "analyzer-route-reconciliation",
                "root": str(tmp_path),
            },
            "applications": {},
            "base_url": "/api",
        },
        openapi=openapi,
        router=router,
        model_catalog=catalog,
        stack_catalog=build_stack_catalog(Stack, [Stack(AnalyzerRouteSurface)]),
        output_dir=tmp_path,
        options=ClientGenerationOptions(base_url="/api"),
    )
    artifact = json.loads(Path(summary["artifacts"]).read_text(encoding="utf-8"))
    snapshot = metadata_snapshot_from_artifact_v3(
        artifact,
        source=MetadataSource(artifacts_path=tmp_path),
    )
    source_text = """
from stackemic import BaseModel, GET, POST

class AnalyzerRouteSurface(BaseModel):
    __route__ = "generation"

    @POST("dispatch")
    def dispatch(self) -> dict[str, bool]:
        return {"ok": True}

    @GET("")
    def root(self) -> dict[str, bool]:
        return {"ok": True}

    @GET()
    def status(self) -> dict[str, bool]:
        return {"ok": True}
"""
    source = index_source(tmp_path / "surface.py", source_text)
    document = reconcile_source_metadata(
        source,
        snapshot,
        source_module=AnalyzerRouteSurface.__module__,
    )
    codes = {diagnostic.code for diagnostic in run_all_rules(document)}

    assert not codes & {
        "STACKEMIC_ROUTE_MISSING_IN_METADATA",
        "STACKEMIC_ROUTE_MISSING_IN_SOURCE",
        "STACKEMIC_ROUTE_PATH_MISMATCH",
    }
    assert {endpoint.metadata.path for endpoint in document.endpoints if endpoint.metadata} == {
        "/api/generation",
        "/api/generation/dispatch",
        "/api/generation/status",
    }
    assert all(contract.metadata is not None for contract in document.method_contracts)

    mismatched = reconcile_source_metadata(
        index_source(
            tmp_path / "surface.py",
            source_text.replace('@POST("dispatch")', '@POST("different")'),
        ),
        snapshot,
        source_module=AnalyzerRouteSurface.__module__,
    )
    mismatch_codes = {diagnostic.code for diagnostic in run_all_rules(mismatched)}

    assert {
        "STACKEMIC_ROUTE_MISSING_IN_METADATA",
        "STACKEMIC_ROUTE_MISSING_IN_SOURCE",
    } <= mismatch_codes
    assert "STACKEMIC_METHOD_STATE_UNAVAILABLE" not in mismatch_codes


def test_analyze_file_ignores_sibling_metadata_and_resolves_an_aliased_imported_primary(
    tmp_path: Path,
) -> None:
    runs_stack, _ = _write_application(tmp_path)
    resolver = _StaticResolver(_snapshot())
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path), resolver=resolver)

    result = analyzer.analyze_file(runs_stack)

    assert resolver.calls == 1
    assert {
        diagnostic.code
        for diagnostic in result.diagnostics
        if diagnostic.code
        in {
            "STACKEMIC_METADATA_MODEL_MISSING_FROM_SOURCE",
            "STACKEMIC_ROUTE_MISSING_IN_SOURCE",
            "STACKEMIC_STACK_PRIMARY_INVALID",
        }
    } == set()


def test_analyze_files_reconciles_multiple_domains_and_separate_orbit_once(
    tmp_path: Path,
) -> None:
    runs_stack, reviews_stack = _write_application(tmp_path)
    orbit = tmp_path / "app.py"
    resolver = _StaticResolver(_snapshot())
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path), resolver=resolver)

    batch = analyzer.analyze_files((runs_stack, reviews_stack, orbit))

    assert resolver.calls == 1
    assert len(batch.analyses) == 3
    assert not any(
        diagnostic.code
        in {
            "STACKEMIC_METADATA_MODEL_MISSING_FROM_SOURCE",
            "STACKEMIC_ROUTE_MISSING_IN_SOURCE",
            "STACKEMIC_STACK_PRIMARY_INVALID",
        }
        for diagnostic in batch.diagnostics
    )


def test_project_analyzer_reuses_metadata_until_explicit_invalidation(
    tmp_path: Path,
) -> None:
    runs_stack, _ = _write_application(tmp_path)
    resolver = _StaticResolver(_snapshot())
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path), resolver=resolver)

    analyzer.analyze_file(runs_stack)
    analyzer.analyze_file(runs_stack)
    assert resolver.calls == 1

    analyzer.invalidate_metadata()
    analyzer.analyze_file(runs_stack)
    assert resolver.calls == 2


def test_analyze_file_rejects_metadata_with_a_different_transport(
    tmp_path: Path,
) -> None:
    runs_stack, _ = _write_application(tmp_path)
    snapshot = _snapshot()
    mismatched = MetadataSnapshot(
        config=snapshot.config,
        models=snapshot.models,
        routes=(
            MetadataRoute(
                id="Runs:POST:/runs/{run_id}",
                owner="Runs",
                path="/runs/{run_id}",
                http_method="POST",
                method_name="show",
                authored_route="runs/{run_id}",
                owner_id="runs.stack:Runs",
            ),
            snapshot.routes[1],
        ),
        stacks=snapshot.stacks,
        source=snapshot.source,
        artifacts=snapshot.artifacts,
    )
    analyzer = ProjectAnalyzer(
        AnalyzerConfig(project_root=tmp_path),
        resolver=_StaticResolver(mismatched),
    )

    result = analyzer.analyze_file(runs_stack)
    codes = {diagnostic.code for diagnostic in result.diagnostics}

    assert "STACKEMIC_ROUTE_MISSING_IN_METADATA" in codes
    assert "STACKEMIC_ROUTE_MISSING_IN_SOURCE" in codes


def test_analyze_files_reports_metadata_owned_by_a_deleted_module(tmp_path: Path) -> None:
    _, reviews_stack = _write_application(tmp_path)
    reviews_stack.unlink()
    analyzer = ProjectAnalyzer(
        AnalyzerConfig(project_root=tmp_path),
        resolver=_StaticResolver(_snapshot()),
    )

    batch = analyzer.analyze_files((reviews_stack,))
    codes = {diagnostic.code for diagnostic in batch.diagnostics}

    assert "STACKEMIC_METADATA_MODEL_MISSING_FROM_SOURCE" in codes
    assert "STACKEMIC_ROUTE_MISSING_IN_SOURCE" in codes


def test_invalid_metadata_emits_only_resolution_failure_and_source_diagnostics(
    tmp_path: Path,
) -> None:
    source = tmp_path / "invalid.py"
    source.write_text(
        """from stackemic import BaseModel, GET, Stack

class User(Stack(BaseModel)):
    @GET("/users")
    def list():
        return []
""",
        encoding="utf-8",
    )
    resolver = _StaticResolver(
        _snapshot(),
        status="invalid",
        diagnostics=(
            MetadataDiagnostic(
                code="STACKEMIC_METADATA_CONFIG_INVALID",
                message="metadata config is malformed",
            ),
        ),
        provenance="artifact",
    )
    analyzer = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path), resolver=resolver)

    result = analyzer.analyze_file(source)
    codes = {diagnostic.code for diagnostic in result.diagnostics}

    # The graph failure is project state: the file has no `Stackemic(...)` call to carry it.
    assert analyzer.graph_state().code == "STACKEMIC_METADATA_CONFIG_INVALID"
    assert "STACKEMIC_METADATA_CONFIG_INVALID" not in codes
    assert "STACKEMIC_ENDPOINT_SELF_REQUIRED" in codes
    assert not codes & {
        "STACKEMIC_METADATA_MODEL_MISSING",
        "STACKEMIC_METADATA_MODEL_MISSING_FROM_SOURCE",
        "STACKEMIC_ROUTE_MISSING_IN_METADATA",
        "STACKEMIC_ROUTE_MISSING_IN_SOURCE",
        "STACKEMIC_METADATA_RECONCILE_MISS",
        "STACKEMIC_METHOD_STATE_UNAVAILABLE",
    }


def test_artifact_metadata_uses_structural_reconciliation(
    tmp_path: Path,
) -> None:
    source = tmp_path / "fresh.py"
    source.write_text(
        "from stackemic import BaseModel, Stack\n\nclass Fresh(Stack(BaseModel)):\n    pass\n",
        encoding="utf-8",
    )
    analyzer = ProjectAnalyzer(
        AnalyzerConfig(project_root=tmp_path),
        resolver=_StaticResolver(
            _snapshot(application_root=tmp_path.resolve()),
            provenance="artifact",
        ),
    )

    result = analyzer.analyze_file(source)
    codes = {diagnostic.code for diagnostic in result.diagnostics}

    assert codes == set()
    assert analyzer.graph_state().code == "STACKEMIC_METADATA_APPLICATION_MISMATCH"


def test_analyzer_uses_imported_hybrid_metadata_fields_for_method_contracts(
    tmp_path: Path,
) -> None:
    source = tmp_path / "api" / "knowledge.py"
    source.parent.mkdir()
    source.write_text(
        """from stackemic import GET, Stack
from project.models import KnowledgeBase, KnowledgeChunk

class KnowledgeBases(Stack(KnowledgeBase, KnowledgeChunk)):
    @GET("{kb_id}/chunks/{chunk_index}")
    def chunk(self, kb_id, chunk_index):
        return {"kb_id": kb_id, "chunk_index": chunk_index}
""",
        encoding="utf-8",
    )
    snapshot = MetadataSnapshot(
        config={},
        models={
            "project.models:KnowledgeBase": MetadataModel(
                name="KnowledgeBase",
                module="project.models",
                tablename="knowledge_bases",
                route_base="knowledge_bases",
                fields=(MetadataField(name="kb_id", type="str"),),
            ),
            "project.models:KnowledgeChunk": MetadataModel(
                name="KnowledgeChunk",
                module="project.models",
                tablename="knowledge_chunks",
                route_base="knowledge_chunks",
                fields=(MetadataField(name="chunk_index", type="int"),),
            ),
            "api.knowledge:KnowledgeBases": MetadataModel(
                name="KnowledgeBases",
                module="api.knowledge",
                tablename="knowledge_bases_surface",
                route_base="knowledge_bases",
            ),
        },
        routes=(
            MetadataRoute(
                id="KnowledgeBases:GET:/knowledge_bases/{kb_id}/chunks/{chunk_index}",
                owner="KnowledgeBases",
                path="/knowledge_bases/{kb_id}/chunks/{chunk_index}",
                http_method="GET",
                method_name="chunk",
                authored_route="{kb_id}/chunks/{chunk_index}",
                owner_id="api.knowledge:KnowledgeBases",
            ),
        ),
        stacks={},
        source=MetadataSource(),
        artifacts=MetadataArtifacts(),
        application_root=tmp_path.resolve(),
    )
    analyzer = ProjectAnalyzer(
        AnalyzerConfig(project_root=tmp_path),
        resolver=_StaticResolver(snapshot, provenance="artifact"),
    )

    result = analyzer.analyze_file(source)
    codes = {diagnostic.code for diagnostic in result.diagnostics}

    assert "STACKEMIC_EXTERNAL_PARAM_TYPE_REQUIRED" not in codes


def test_wrong_application_metadata_suppresses_derivative_diagnostics(
    tmp_path: Path,
) -> None:
    source = tmp_path / "plugin.py"
    source.write_text(
        "from stackemic import BaseModel, Stack\n\nclass PluginRun(Stack(BaseModel)):\n    pass\n",
        encoding="utf-8",
    )
    analyzer = ProjectAnalyzer(
        AnalyzerConfig(project_root=tmp_path),
        resolver=_StaticResolver(_snapshot()),
    )

    result = analyzer.analyze_file(source)
    codes = {diagnostic.code for diagnostic in result.diagnostics}

    assert analyzer.graph_state().code == "STACKEMIC_METADATA_APPLICATION_MISMATCH"
    assert "STACKEMIC_METADATA_MODEL_MISSING" not in codes
    assert "STACKEMIC_ROUTE_MISSING_IN_METADATA" not in codes


def test_src_import_root_is_used_for_exact_application_identity(
    tmp_path: Path,
) -> None:
    source = tmp_path / "src" / "pkg" / "models.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        "from stackemic import BaseModel, Stack\n\nclass User(Stack(BaseModel)):\n    pass\n",
        encoding="utf-8",
    )
    snapshot = MetadataSnapshot(
        config={},
        models={
            "pkg.models:User": MetadataModel(
                name="User",
                module="pkg.models",
                tablename="users",
                route_base="users",
            )
        },
        routes=(),
        stacks={},
        source=MetadataSource(module="pkg.app", symbol="app"),
        artifacts=MetadataArtifacts(),
    )

    result = ProjectAnalyzer(
        AnalyzerConfig(project_root=tmp_path),
        resolver=_StaticResolver(snapshot),
    ).analyze_file(source)

    assert "STACKEMIC_METADATA_APPLICATION_MISMATCH" not in {
        diagnostic.code for diagnostic in result.diagnostics
    }
    assert result.document.models[0].module == "pkg.models"
    assert result.document.models[0].metadata is not None


def test_same_class_name_in_another_module_is_not_trusted(
    tmp_path: Path,
) -> None:
    source = tmp_path / "src" / "host" / "models.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        "from stackemic import BaseModel, Stack\n\nclass User(Stack(BaseModel)):\n    pass\n",
        encoding="utf-8",
    )
    snapshot = MetadataSnapshot(
        config={},
        models={
            "plugin.models:User": MetadataModel(
                name="User",
                module="plugin.models",
                tablename="users",
                route_base="users",
            )
        },
        routes=(),
        stacks={},
        source=MetadataSource(module="plugin.app", symbol="app"),
        artifacts=MetadataArtifacts(),
    )

    analyzer = ProjectAnalyzer(
        AnalyzerConfig(project_root=tmp_path),
        resolver=_StaticResolver(snapshot),
    )
    result = analyzer.analyze_file(source)

    assert analyzer.graph_state().code == "STACKEMIC_METADATA_APPLICATION_MISMATCH"
    assert result.document.models[0].metadata is None


def test_unserved_models_in_the_package_of_the_app_are_drift(tmp_path: Path) -> None:
    source = tmp_path / "src" / "pkg" / "orphan.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        "from stackemic import BaseModel, Stack\n\nclass Orphan(Stack(BaseModel)):\n    pass\n",
        encoding="utf-8",
    )
    snapshot = MetadataSnapshot(
        config={},
        models={
            "pkg.models:User": MetadataModel(
                name="User", module="pkg.models", tablename="users", route_base="users"
            )
        },
        routes=(),
        stacks={},
        source=MetadataSource(module="pkg.app", symbol="app"),
        artifacts=MetadataArtifacts(),
    )
    analyzer = ProjectAnalyzer(
        AnalyzerConfig(project_root=tmp_path), resolver=_StaticResolver(snapshot)
    )

    result = analyzer.analyze_file(source)

    assert analyzer.graph_state().state == "loaded"
    assert "STACKEMIC_METADATA_MODEL_MISSING" in {item.code for item in result.diagnostics}
