from __future__ import annotations

import importlib
import tomllib
from dataclasses import FrozenInstanceError
from pathlib import Path
from types import SimpleNamespace

import pytest
import stackemic.vectors as vectors_module
from packaging.requirements import Requirement
from stackemic.adapters.lancedb import LanceDB
from stackemic.embeddings import DeterministicEmbedder
from stackemic.vectors import VectorBackendBuildResult, VectorBackendProvider


def test_package_exports_canonical_vector_and_embedding_types() -> None:
    assert LanceDB is not None
    assert not hasattr(importlib.import_module("stackemic.adapters.lancedb"), "OpenAIEmbedder")
    assert vectors_module.VectorBackendProvider is VectorBackendProvider
    assert not hasattr(vectors_module, "VectorAdapter")
    assert not hasattr(vectors_module, "VectorAdapterBuildResult")


def test_lancedb_implements_vector_backend_provider_contract() -> None:
    adapter = LanceDB()
    assert LanceDB.name == "lancedb"
    assert isinstance(adapter, VectorBackendProvider)


def test_default_options_are_storage_only() -> None:
    adapter = LanceDB()

    assert adapter.enabled is True
    assert adapter.required is False
    assert adapter.uri is None
    assert adapter.api_key is None
    assert adapter.region is None
    assert adapter.table_prefix == ""
    assert adapter.index_options == {}
    assert adapter.upsert_chunk_size == 1_000
    assert adapter.delete_chunk_size == 10_000
    assert not hasattr(adapter, "embedder")
    assert not hasattr(adapter, "embedding_model")
    assert not hasattr(adapter, "dimensions")


def test_storage_options_are_customizable_and_frozen() -> None:
    adapter = LanceDB(
        uri="lancedb://localhost",
        api_key="storage-key",
        region="us-east-1",
        table_prefix="app_",
        index_options={"ivf_centroids": 100},
        upsert_chunk_size=64,
        delete_chunk_size=500,
    )

    assert adapter.uri == "lancedb://localhost"
    assert adapter.api_key == "storage-key"
    assert adapter.region == "us-east-1"
    assert adapter.table_prefix == "app_"
    assert adapter.index_options == {"ivf_centroids": 100}
    assert adapter.upsert_chunk_size == 64
    assert adapter.delete_chunk_size == 500
    with pytest.raises(FrozenInstanceError):
        adapter.uri = "changed"  # type: ignore[misc]


@pytest.mark.parametrize("removed", ["embedder", "embedding_model", "dimensions"])
def test_removed_embedding_options_are_rejected(removed: str) -> None:
    with pytest.raises(TypeError, match="unexpected keyword"):
        LanceDB(**{removed: "removed"})


def test_build_has_no_embedding_surface() -> None:
    result = LanceDB(uri="mem://test").build_vector_backend(files=None)

    assert isinstance(result, VectorBackendBuildResult)
    assert "embeddings" not in result.metadata
    for removed in ("embed_text", "embed_texts", "embedding_identity", "embedding_names"):
        assert not hasattr(result.backend, removed)


def test_build_rejects_the_removed_embeddings_argument() -> None:
    with pytest.raises(TypeError, match="unexpected keyword"):
        LanceDB(uri="mem://test").build_vector_backend(
            embeddings={"semantic": DeterministicEmbedder(dimensions=3)},  # type: ignore[call-arg]
            files=None,
        )


def test_vector_backend_config_contains_no_embedding_guess() -> None:
    adapter = LanceDB(
        uri="mem://test",
        table_prefix="pfx_",
        index_options={"ivf_centroids": 100},
        upsert_chunk_size=64,
        delete_chunk_size=500,
    )

    assert adapter.vector_backend_config() == {
        "table_prefix": "pfx_",
        "index_options": {"ivf_centroids": 100},
        "upsert_chunk_size": 64,
        "delete_chunk_size": 500,
        "required": False,
        "search_modes": ["semantic", "fts", "fuzzy", "hybrid"],
    }


@pytest.mark.asyncio
async def test_readiness_contract() -> None:
    assert await LanceDB(required=False).check_vector_readiness(object()) is True
    assert await LanceDB(required=True).check_vector_readiness(object()) == (
        False,
        "lancedb_unavailable",
    )

    class Backend:
        def _ensure_connected(self) -> None:
            return None

        async def health(self) -> dict[str, str]:
            return {"status": "connected"}

    app = SimpleNamespace(vector_backend=Backend())
    assert await LanceDB(required=True).check_vector_readiness(app) is True


def test_default_uri_is_unset_and_comes_from_the_data_location(tmp_path: Path) -> None:
    class Files:
        def framework_dir(self, location: str, name: str) -> Path:
            assert (location, name) == ("data", "lancedb")
            return tmp_path / "data" / "_stackemic" / "lancedb"

    provider = LanceDB()
    assert provider.uri is None
    assert "uri" not in provider.vector_backend_config()
    result = provider.build_vector_backend(files=Files())
    assert result.metadata["uri"] == str(tmp_path / "data" / "_stackemic" / "lancedb")


def test_an_explicit_uri_does_not_touch_the_files_api() -> None:
    result = LanceDB(uri="mem://test").build_vector_backend(files=None)
    assert result.metadata["uri"] == "mem://test"


def test_lancedb_manifest_has_no_embedding_extras() -> None:
    manifest = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )

    assert "optional-dependencies" not in manifest["project"]


def test_core_manifest_owns_the_embedding_extras() -> None:
    manifest = tomllib.loads(
        (Path(__file__).resolve().parents[3] / "stackemic" / "pyproject.toml").read_text(
            encoding="utf-8"
        )
    )
    extras = manifest["project"]["optional-dependencies"]

    assert {Requirement(item).name for item in extras["openai"]} == {"openai"}
    assert {Requirement(item).name for item in extras["transformers"]} == {"transformers", "torch"}
    assert {Requirement(item).name for item in extras["sentence-transformers"]} == {
        "sentence-transformers",
        "torch",
    }
