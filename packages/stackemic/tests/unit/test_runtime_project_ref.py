from __future__ import annotations

from pathlib import Path

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref
from stackemic.schema import Integer, Mapped, mapped_column


def test_runtime_project_ref_uses_key_independent_of_root(tmp_path: Path):
    first = build_runtime_project_ref(project_key="demo", project_root=tmp_path / "a")
    second = build_runtime_project_ref(project_key="demo", project_root=tmp_path / "b")

    assert first.key == second.key == "demo"
    assert first.project_root != second.project_root


def test_runtime_project_ref_rejects_blank_key(tmp_path: Path):
    import pytest

    with pytest.raises(ValueError, match="project_key must be a nonblank string"):
        build_runtime_project_ref(project_key=" ", project_root=tmp_path)


def test_stackemic_uses_project_key_as_its_only_identifier(tmp_path: Path):
    import pytest

    class Demo(Stack(BaseModel)):
        __tablename__ = "identity_demo"
        id: Mapped[int] = mapped_column(Integer, primary_key=True)

        @GET
        def ping(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic("demo", stacks=[Demo], database=SQLite(":memory:"), project_root=tmp_path)
    assert app.project_key == app.runtime_project_ref.key == app.name == "demo"

    with pytest.raises(TypeError):
        Stackemic("demo", project_key="other", database=SQLite(":memory:"), project_root=tmp_path)
    with pytest.raises(TypeError):
        Stackemic(name="demo", database=SQLite(":memory:"), project_root=tmp_path)
