from __future__ import annotations

import importlib.util
import shutil
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
EXTENSION_VERSION = "0.3.0"
PIP_VERSION = "26.3"


def _load_builder() -> ModuleType:
    path = REPO_ROOT / "tools" / "build_vscode_wheelhouse.py"
    spec = importlib.util.spec_from_file_location("build_vscode_wheelhouse_under_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wheel(directory: Path, name: str, version: str) -> Path:
    distribution = name.replace("-", "_")
    path = directory / f"{distribution}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            f"{distribution}-{version}.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        )
    return path


@pytest.fixture
def builder(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    module = _load_builder()
    monkeypatch.setattr(module, "_pip_version", lambda: PIP_VERSION)
    return module


@pytest.fixture
def candidates(tmp_path: Path, builder: ModuleType) -> Path:
    directory = tmp_path / "candidates"
    directory.mkdir()
    for name in builder.REQUIRED_PACKAGES:
        _wheel(directory, name, EXTENSION_VERSION)
    return directory


def _fake_download(
    monkeypatch: pytest.MonkeyPatch,
    builder: ModuleType,
    *,
    resolves_pip: bool,
) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(command: list[str], **_: object) -> None:
        calls.append(command)
        destination = Path(command[command.index("--dest") + 1])
        for argument in command:
            if argument.endswith(".whl"):
                shutil.copy2(argument, destination)
        if resolves_pip:
            _wheel(destination, "pip", PIP_VERSION)

    monkeypatch.setattr(builder.subprocess, "run", run)
    return calls


def test_wheelhouse_bundles_the_exact_pip_of_the_build_interpreter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    builder: ModuleType,
    candidates: Path,
) -> None:
    calls = _fake_download(monkeypatch, builder, resolves_pip=True)

    manifest = builder.build_wheelhouse(candidates, tmp_path / "wheelhouse", EXTENSION_VERSION)

    assert len(calls) == 1
    assert f"pip=={PIP_VERSION}" in calls[0]
    assert manifest["packages"]["pip"] == PIP_VERSION
    assert {wheel["name"] for wheel in manifest["wheels"]} >= {"pip", "stackemic-lsp"}
    assert (tmp_path / "wheelhouse" / f"pip-{PIP_VERSION}-py3-none-any.whl").is_file()


def test_wheelhouse_without_pip_is_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    builder: ModuleType,
    candidates: Path,
) -> None:
    _fake_download(monkeypatch, builder, resolves_pip=False)

    with pytest.raises(ValueError, match=f"pip=={PIP_VERSION}"):
        builder.build_wheelhouse(candidates, tmp_path / "wheelhouse", EXTENSION_VERSION)


def test_pip_version_reads_the_build_interpreter(monkeypatch: pytest.MonkeyPatch) -> None:
    module = _load_builder()
    monkeypatch.setattr(module.importlib.metadata, "version", lambda name: f"{name}-version")

    assert module._pip_version() == "pip-version"
