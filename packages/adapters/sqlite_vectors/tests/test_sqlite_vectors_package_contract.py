from __future__ import annotations

import subprocess
import sys
import textwrap
import tomllib
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from packaging.requirements import Requirement
from stackemic.adapters.sqlite_vectors import SQLiteVectors
from stackemic.vectors import VectorBackendProvider


def test_the_provider_has_storage_options_only() -> None:
    provider = SQLiteVectors()

    assert isinstance(provider, VectorBackendProvider)
    assert (provider.name, provider.enabled, provider.required) == ("sqlite-vectors", True, False)
    assert provider.vector_backend_config() == {
        "cache_bytes": 256 * 1024 * 1024,
        "snapshot_retention_seconds": 3600.0,
        "required": False,
        "search_modes": ["semantic", "fts", "hybrid"],
    }


def test_the_default_file_is_in_the_framework_data_folder(tmp_path: Path) -> None:
    class Files:
        def framework_dir(self, location: str, name: str) -> Path:
            assert (location, name) == ("data", "sqlite-vectors")
            return tmp_path

    result = SQLiteVectors().build_vector_backend(files=Files())

    assert result.metadata["path"] == str(tmp_path / "vectors.db")
    assert not (tmp_path / "vectors.db").exists()


def test_an_explicit_file_becomes_absolute(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)

    result = SQLiteVectors(path="data/own.db").build_vector_backend(files=None)

    assert result.metadata["path"] == str(tmp_path / "data" / "own.db")


@pytest.mark.parametrize(
    ("options", "error"),
    [
        ({"path": ":memory:"}, ValueError),
        ({"path": " "}, ValueError),
        ({"path": "file:vectors.db?mode=memory"}, ValueError),
        ({"cache_bytes": -1}, ValueError),
        ({"cache_bytes": 1.5}, TypeError),
        ({"snapshot_retention": 3600}, TypeError),
        ({"snapshot_retention": timedelta(seconds=-1)}, ValueError),
        ({"enabled": "vectors.db"}, TypeError),
    ],
)
def test_invalid_options_are_refused(options: dict[str, Any], error: type[Exception]) -> None:
    with pytest.raises(error):
        SQLiteVectors(**options)


async def test_readiness_checks_the_file_only_when_vectors_are_required(tmp_path: Path) -> None:
    good = SQLiteVectors(path=tmp_path / "vectors.db").build_vector_backend(files=None).backend
    bad = SQLiteVectors(path=tmp_path).build_vector_backend(files=None).backend
    required = SQLiteVectors(required=True)

    assert await SQLiteVectors().check_vector_readiness(object()) is True
    assert await required.check_vector_readiness(SimpleNamespace(vector_backend=good)) is True
    for app in (object(), SimpleNamespace(vector_backend=bad)):
        assert await required.check_vector_readiness(app) == (False, "sqlite_vectors_unavailable")


def test_the_package_needs_only_core_and_numpy() -> None:
    root = Path(__file__).resolve().parents[1]
    manifest = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))

    names = {Requirement(item).name for item in manifest["project"]["dependencies"]}
    assert names == {"stackemic-core", "numpy"}


def test_an_application_searches_without_lancedb_and_pyarrow(tmp_path: Path) -> None:
    script = textwrap.dedent(
        """
        import sys
        from pathlib import Path
        from typing import Literal

        class Blocked:
            def find_spec(self, name, path=None, target=None):
                if name.split(".")[0] in {"lancedb", "pyarrow", "lance"} or name == (
                    "stackemic.adapters.lancedb"
                ):
                    raise ModuleNotFoundError(f"blocked: {name}", name=name)

        sys.meta_path.insert(0, Blocked())

        from stackemic import GET, POST, BaseModel, Stack, Stackemic
        from stackemic.adapters.sqlite_vectors import SQLiteVectors
        from stackemic.embeddings import DeterministicEmbedder
        from stackemic.tooling.testing.helpers import LifespanTestClient, testing_database_for
        from stackemic.vectors import Embed, Key, Vector, VectorModel, Vectors

        class Passage(VectorModel):
            __tablename__ = "passages"
            __vector__ = {"fts": {"field": "text"}}
            passage_id: Key[str]
            text: Embed[Literal["semantic"]]
            vector: Vector[16]

        class Library(Stack(BaseModel)):
            __tablename__ = "library"

            @POST("add")
            async def add(self, text: str) -> dict[str, int]:
                return {"added": await Vectors.add(Passage(passage_id=text, id=text, text=text))}

            @GET("find")
            async def find(self, text: str) -> list[str]:
                found = await Vectors.resource(Passage).query(query=text).search()
                return [result.id for result in found.results]

        app = Stackemic(
            "library",
            stacks=[Library],
            database=testing_database_for([Library]),
            vectors=SQLiteVectors(path=Path(sys.argv[1]) / "vectors.db", required=True),
            embeddings={"semantic": DeterministicEmbedder(dimensions=16)},
            policy_defaults={"auth": {"enabled": False, "required": False}},
        )
        client = LifespanTestClient(app.app)
        for text in ("red apple", "blue car"):
            response = client.post("/library/add", json={"text": text})
            assert response.status_code < 300, response.text
        response = client.get("/library/find", params={"text": "red apple"})
        assert response.status_code == 200, response.text
        assert response.json()[0] == "red apple", response.text
        assert not {"lancedb", "pyarrow"} & set(sys.modules)
        print("searched")
        """
    )

    source = tmp_path / "library_app.py"
    source.write_text(script, encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(source), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=tmp_path,
    )

    assert result.returncode == 0, result.stderr[-3000:]
    assert result.stdout.strip().endswith("searched")
