from pathlib import Path

from stackemic.tooling.analysis import import_identity
from stackemic.tooling.analysis.config import AnalyzerConfig
from stackemic.tooling.analysis.import_identity import (
    model_id,
    module_name_for_path,
    python_import_roots,
)


def test_src_layout_resolves_without_src_prefix(tmp_path: Path) -> None:
    source = tmp_path / "src" / "pkg" / "models.py"
    source.parent.mkdir(parents=True)
    source.write_text("", encoding="utf-8")

    roots = python_import_roots(AnalyzerConfig(project_root=tmp_path))

    assert module_name_for_path(source, roots) == "pkg.models"
    assert model_id(module_name_for_path(source, roots), "User") == ("pkg.models:User")


def test_package_init_resolves_to_package(tmp_path: Path) -> None:
    source = tmp_path / "src" / "pkg" / "__init__.py"
    source.parent.mkdir(parents=True)
    source.write_text("", encoding="utf-8")

    assert (
        module_name_for_path(
            source,
            python_import_roots(AnalyzerConfig(project_root=tmp_path)),
        )
        == "pkg"
    )


def test_deepest_configured_import_root_wins(tmp_path: Path) -> None:
    source = tmp_path / "src" / "nested" / "pkg" / "models.py"
    source.parent.mkdir(parents=True)
    source.write_text("", encoding="utf-8")
    config = AnalyzerConfig(
        project_root=tmp_path,
        metadata_import_paths=("src/nested",),
    )

    assert module_name_for_path(source, python_import_roots(config)) == ("pkg.models")


def test_explicit_import_root_precedes_implicit_src_root(tmp_path: Path) -> None:
    source = tmp_path / "src" / "pkg" / "models.py"
    source.parent.mkdir(parents=True)
    source.write_text("", encoding="utf-8")
    config = AnalyzerConfig(
        project_root=tmp_path,
        metadata_import_paths=(tmp_path.as_posix(),),
    )

    roots = python_import_roots(config)

    assert roots[0] == tmp_path.resolve()
    assert module_name_for_path(source, roots) == "src.pkg.models"


def test_path_outside_import_roots_has_no_identity(tmp_path: Path) -> None:
    outside = tmp_path.parent / "outside.py"

    assert (
        module_name_for_path(
            outside,
            python_import_roots(AnalyzerConfig(project_root=tmp_path)),
        )
        is None
    )


def test_nested_setuptools_project_discovers_its_declared_import_root(
    tmp_path: Path,
) -> None:
    package_root = tmp_path / "packages" / "catalog"
    source = package_root / "python" / "catalog" / "domains" / "models.py"
    source.parent.mkdir(parents=True)
    source.write_text("", encoding="utf-8")
    (package_root / "pyproject.toml").write_text(
        (
            "[tool.setuptools.packages.find]\n"
            'where = ["python"]\n\n'
            "[tool.setuptools.package-dir]\n"
            '"" = "python"\n'
        ),
        encoding="utf-8",
    )

    roots = python_import_roots(AnalyzerConfig(project_root=package_root))

    assert package_root.joinpath("python").resolve() in roots
    assert module_name_for_path(source, roots) == "catalog.domains.models"


def test_pyproject_pythonpath_entries_are_import_roots(tmp_path: Path) -> None:
    source = tmp_path / "services" / "api" / "src" / "demo" / "models.py"
    source.parent.mkdir(parents=True)
    source.write_text("", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        ('[tool.pytest.ini_options]\npythonpath = ["services/api/src"]\n'),
        encoding="utf-8",
    )

    assert (
        module_name_for_path(
            source,
            python_import_roots(AnalyzerConfig(project_root=tmp_path)),
        )
        == "demo.models"
    )


def test_application_root_is_an_import_root_without_pyproject(
    tmp_path: Path,
) -> None:
    package = tmp_path / "components" / "service" / "python" / "service"
    source = package / "models.py"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    source.write_text("", encoding="utf-8")

    roots = python_import_roots(AnalyzerConfig(project_root=package.parent))

    assert package.parent.resolve() in roots
    assert module_name_for_path(source, roots) == "service.models"


def test_import_root_discovery_reads_only_application_root_pyproject(
    tmp_path: Path,
    monkeypatch,
) -> None:
    nested = tmp_path / "trees" / "copy"
    nested.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    (nested / "pyproject.toml").write_text("[project]\nname = 'copy'\n", encoding="utf-8")
    original_read = import_identity._read_pyproject
    calls = 0

    def counted_read(path: Path):
        nonlocal calls
        calls += 1
        return original_read(path)

    monkeypatch.setattr(import_identity, "_read_pyproject", counted_read)

    python_import_roots(AnalyzerConfig(project_root=tmp_path))

    assert calls == 1
