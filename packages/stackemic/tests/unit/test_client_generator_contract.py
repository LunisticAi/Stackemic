from __future__ import annotations

import json
from pathlib import Path

from stackemic.runtime.codegen.artifacts.client_generation.export.write import write_json
from stackemic.runtime.codegen.artifacts.client_generation.generator import (
    ClientGenerationOptions,
    generate_typescript,
)
from stackemic.runtime.codegen.artifacts.client_generation.schema_export import (
    export_normalized_schema,
)


def test_normalized_schema_export() -> None:
    exported = export_normalized_schema({"paths": {"/x": {}}, "components": {"schemas": {"A": {}}}})
    assert "paths" in exported
    assert "components" in exported


def test_generator_facade_delegates_to_export_modules() -> None:
    root = Path(__file__).resolve().parents[4]
    generator_source = (
        root
        / "packages/stackemic/src/stackemic/runtime/codegen/artifacts/client_generation/generator.py"
    ).read_text(encoding="utf-8")
    schema_export_source = (
        root
        / "packages/stackemic/src/stackemic/runtime/codegen/artifacts/client_generation/schema_export.py"
    ).read_text(encoding="utf-8")
    assert ".emitters." not in generator_source
    assert "from .export.endpoints import" in schema_export_source
    assert "from .export.router_annotations import" in schema_export_source
    assert "from .export.openapi_annotations import" in schema_export_source
    assert "from .export.stacks import" in schema_export_source
    assert "from .export.write import" in schema_export_source


def test_dead_emitters_removed() -> None:
    root = Path(__file__).resolve().parents[4]
    assert not (
        root
        / "packages/stackemic/src/stackemic/runtime/codegen/artifacts/client_generation/emitters/typescript.py"
    ).exists()
    assert not (
        root
        / "packages/stackemic/src/stackemic/runtime/codegen/artifacts/client_generation/emitters/devtools.py"
    ).exists()


def test_generator_emits_strict_artifact_contract(tmp_path: Path) -> None:
    summary = generate_typescript(
        manifest={
            "application": {
                "id": "client-generator-contract-tests",
                "root": str(tmp_path.resolve()),
            },
            "applications": {},
            "base_url": "/api",
        },
        openapi={
            "paths": {"/users": {"get": {"operationId": "User_get"}}},
            "components": {"schemas": {}},
        },
        router={"stacks": []},
        model_catalog={},
        stack_catalog={},
        output_dir=tmp_path,
        options=ClientGenerationOptions(),
    )
    artifact = json.loads((tmp_path / "stackemic.artifacts.json").read_text(encoding="utf-8"))
    assert artifact["version"] == 3
    assert "endpoints" in artifact
    assert "stacks" in artifact
    assert "models" in artifact
    assert summary["artifacts"].endswith("stackemic.artifacts.json")


def test_write_json_overwrites_existing_artifact_file(tmp_path: Path) -> None:
    path = tmp_path / "stackemic.artifacts.json"
    path.write_text('{"version": 1}{"corrupt": true}', encoding="utf-8")

    write_json(path, {"version": 2, "models": {}})

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload == {"models": {}, "version": 2}
