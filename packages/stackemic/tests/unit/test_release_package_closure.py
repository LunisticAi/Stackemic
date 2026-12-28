from __future__ import annotations

import importlib.util
import io
import json
import tarfile
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[4]


def _load_tool() -> ModuleType:
    path = ROOT / "tools" / "check_release_packages.py"
    spec = importlib.util.spec_from_file_location("check_release_packages", path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"unable to load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_package(
    root: Path,
    outdir: Path,
    *,
    slug: str,
    name: str,
    version: str,
    requirements: tuple[str, ...] = (),
) -> Path:
    package_root = Path("packages") / slug
    package_dir = root / package_root
    package_dir.mkdir(parents=True)
    (package_dir / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\n',
        encoding="utf-8",
    )
    metadata = "\n".join(
        (
            "Metadata-Version: 2.4",
            f"Name: {name}",
            f"Version: {version}",
            "License-Expression: MPL-2.0",
            "License-File: LICENSE",
            *(f"Requires-Dist: {requirement}" for requirement in requirements),
            "",
        )
    ).encode()
    normalized = name.replace("-", "_")
    license_text = (root / "LICENSE").read_bytes()
    wheel = outdir / f"{normalized}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, mode="w") as archive:
        archive.writestr(
            f"{normalized}-{version}.dist-info/licenses/LICENSE",
            license_text,
        )
        archive.writestr(f"{normalized}-{version}.dist-info/METADATA", metadata)
    sdist = outdir / f"{name}-{version}.tar.gz"
    with tarfile.open(sdist, mode="w:gz") as archive:
        for member_name, content in (
            (f"{name}-{version}/LICENSE", license_text),
            (f"{name}-{version}/PKG-INFO", metadata),
        ):
            info = tarfile.TarInfo(member_name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return package_root


def _release_fixture(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    requirement: str = "stackemic-beta>=1.2,<1.3",
) -> tuple[ModuleType, Path]:
    tool = _load_tool()
    (tmp_path / "LICENSE").write_text("canonical license\n", encoding="utf-8")
    outdir = tmp_path / "dist"
    outdir.mkdir()
    roots = [
        _write_package(
            tmp_path,
            outdir,
            slug="alpha",
            name="stackemic-alpha",
            version="1.2.0",
            requirements=(requirement,),
        ),
        _write_package(
            tmp_path,
            outdir,
            slug="beta",
            name="stackemic-beta",
            version="1.2.7",
        ),
    ]
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "PACKAGE_ROOTS", roots)
    return tool, outdir


def test_dependency_closure_report_is_complete_and_deterministic(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool, outdir = _release_fixture(monkeypatch, tmp_path)
    report_path = tmp_path / "evidence" / "dependency-closure.json"

    first = tool.check_distribution_artifacts(outdir, report_path=report_path)
    first_bytes = report_path.read_bytes()
    second = tool.check_distribution_artifacts(outdir, report_path=report_path)

    assert first == second
    assert report_path.read_bytes() == first_bytes
    assert json.loads(first_bytes) == {
        "distributions": [
            {
                "name": "stackemic-alpha",
                "sdist": "stackemic-alpha-1.2.0.tar.gz",
                "version": "1.2.0",
                "wheel": "stackemic_alpha-1.2.0-py3-none-any.whl",
            },
            {
                "name": "stackemic-beta",
                "sdist": "stackemic-beta-1.2.7.tar.gz",
                "version": "1.2.7",
                "wheel": "stackemic_beta-1.2.7-py3-none-any.whl",
            },
        ],
        "internal_edges": [
            {
                "marker": None,
                "requirement": "stackemic-beta<1.3,>=1.2",
                "source": "stackemic-alpha",
                "target": "stackemic-beta",
                "target_version": "1.2.7",
            }
        ],
        "schema_version": 1,
    }


def test_dependency_closure_rejects_missing_internal_wheel_even_when_count_matches(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool, outdir = _release_fixture(monkeypatch, tmp_path)
    beta_wheel = next(outdir.glob("stackemic_beta-*.whl"))
    beta_wheel.unlink()
    duplicate = outdir / "stackemic_alpha-1.2.1-py3-none-any.whl"
    duplicate.write_bytes(next(outdir.glob("stackemic_alpha-*.whl")).read_bytes())

    with pytest.raises(
        RuntimeError,
        match=("(?s)duplicate wheel for stackemic-alpha.*missing wheel for stackemic-beta"),
    ):
        tool.check_distribution_artifacts(outdir)


def test_dependency_closure_rejects_target_version_outside_specifier(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool, outdir = _release_fixture(
        monkeypatch,
        tmp_path,
        requirement="stackemic-beta>=1.3,<1.4",
    )

    with pytest.raises(RuntimeError, match="does not satisfy"):
        tool.check_distribution_artifacts(outdir)


@pytest.mark.parametrize(
    "requirement",
    (
        "stackemic-beta",
        "stackemic-beta>=1.2",
        "stackemic-beta<1.3",
        "stackemic-beta==1.2.7",
        "stackemic-beta @ https://example.invalid/beta.whl",
        "stackemic-beta @ file:///tmp/beta.whl",
    ),
)
def test_dependency_closure_rejects_noncanonical_internal_requirement(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    requirement: str,
) -> None:
    tool, outdir = _release_fixture(
        monkeypatch,
        tmp_path,
        requirement=requirement,
    )

    with pytest.raises(RuntimeError, match="bounded >= and < range"):
        tool.check_distribution_artifacts(outdir)


def test_dependency_closure_enforces_extra_guarded_internal_edges(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    requirement = 'stackemic-beta>=1.2,<1.3; extra == "all"'
    tool, outdir = _release_fixture(
        monkeypatch,
        tmp_path,
        requirement=requirement,
    )

    report = tool.check_distribution_artifacts(outdir)

    assert report["internal_edges"] == [
        {
            "marker": 'extra == "all"',
            "requirement": 'stackemic-beta<1.3,>=1.2; extra == "all"',
            "source": "stackemic-alpha",
            "target": "stackemic-beta",
            "target_version": "1.2.7",
        }
    ]


def test_dependency_closure_report_must_stay_outside_publish_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool, outdir = _release_fixture(monkeypatch, tmp_path)

    with pytest.raises(ValueError, match="outside the distribution directory"):
        tool.check_distribution_artifacts(
            outdir,
            report_path=outdir / "dependency-closure.json",
        )


def test_core_wheel_requires_exactly_the_shipped_framework_revisions() -> None:
    tool = _load_tool()
    source = ROOT / "packages" / "stackemic" / "src"
    required = tool.CORE_WHEEL_MIGRATION_FILES

    absent = sorted(name for name in required if not (source / name).is_file())
    framework = "stackemic/databases/migrations/framework/"
    shipped = {
        framework + path.name
        for path in (source / framework).glob("*.py")
        if path.name != "__init__.py"
    }

    assert absent == []
    assert {name for name in required if name.startswith(framework)} == shipped


@pytest.mark.parametrize(("version", "accepted"), [("2.1.0", True), ("3.0.0", False)])
def test_a_separately_released_requirement_needs_no_wheel_but_a_fitting_source_version(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    version: str,
    accepted: bool,
) -> None:
    tool, outdir = _release_fixture(monkeypatch, tmp_path, requirement="stackemic-relay>=2,<3")
    relay = tmp_path / "relay"
    relay.mkdir()
    (relay / "pyproject.toml").write_text(
        f'[project]\nname = "stackemic-relay"\nversion = "{version}"\n', encoding="utf-8"
    )
    monkeypatch.setattr(tool, "SEPARATELY_RELEASED", {"stackemic-relay": Path("relay")})

    if not accepted:
        with pytest.raises(RuntimeError, match="does not satisfy stackemic-relay==3.0.0"):
            tool.check_distribution_artifacts(outdir)
        return
    report = tool.check_distribution_artifacts(outdir)
    assert [(edge["target"], edge["target_version"]) for edge in report["internal_edges"]] == [
        ("stackemic-relay", version)
    ]


def test_the_separately_released_packages_are_not_part_of_this_release() -> None:
    tool = _load_tool()
    for name, root in tool.SEPARATELY_RELEASED.items():
        assert root not in tool.PACKAGE_ROOTS
        assert f'name = "{name}"' in (ROOT / root / "pyproject.toml").read_text(encoding="utf-8")
