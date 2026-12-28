"""The native FastMCP relay ships on its own release line, as prebuilt wheels only."""

from __future__ import annotations

import importlib.util
import json
import re
import tomllib
from pathlib import Path
from types import ModuleType

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]
RELAY = ROOT / "packages/adapters/fastmcp/relay"

_TARGETS = {
    "x86_64-unknown-linux-gnu": ("ubuntu-24.04", "2_28"),
    "aarch64-unknown-linux-gnu": ("ubuntu-24.04-arm", "2_28"),
    "x86_64-unknown-linux-musl": ("ubuntu-24.04", "musllinux_1_2"),
    "aarch64-unknown-linux-musl": ("ubuntu-24.04-arm", "musllinux_1_2"),
    "aarch64-apple-darwin": ("macos-15", "off"),
    "x86_64-apple-darwin": ("macos-15", "off"),
    "x86_64-pc-windows-msvc": ("windows-2025", "off"),
    "aarch64-pc-windows-msvc": ("windows-2025", "off"),
}
_PLATFORM_TAGS = (
    "manylinux_2_28_x86_64",
    "manylinux_2_28_aarch64",
    "musllinux_1_2_x86_64",
    "musllinux_1_2_aarch64",
    "macosx_11_0_arm64",
    "macosx_10_12_x86_64",
    "win_amd64",
    "win_arm64",
)


def _tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_relay_release", ROOT / "tools/check_relay_release.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _workflow(name: str) -> dict:
    data = yaml.load(
        (ROOT / ".github/workflows" / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader
    )
    assert isinstance(data, dict)
    return data


def _relay_version() -> str:
    return tomllib.loads((RELAY / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "version"
    ]


def _dist(tmp_path: Path, version: str, tags: tuple[str, ...] = _PLATFORM_TAGS) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir(parents=True)
    for tag in tags:
        (dist / f"stackemic_fastmcp_relay-{version}-py3-none-{tag}.whl").write_bytes(b"wheel")
    (dist / f"stackemic_fastmcp_relay-{version}.tar.gz").write_bytes(b"sdist")
    return dist


def test_relay_has_its_own_version_line() -> None:
    core = tomllib.loads((ROOT / "packages/stackemic/pyproject.toml").read_text(encoding="utf-8"))
    cargo = tomllib.loads((RELAY / "Cargo.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((RELAY / "Cargo.lock").read_text(encoding="utf-8"))
    version = _relay_version()

    assert re.fullmatch(r"[1-9][0-9]*\.[0-9]+\.[0-9]+", version)
    assert version != core["project"]["version"]
    assert cargo["package"]["version"] == version
    assert [p["version"] for p in lock["package"] if p["name"] == "stackemic-fastmcp-relay"] == [
        version
    ]


def test_version_check_accepts_the_matching_tag_only() -> None:
    tool = _tool()
    version = _relay_version()

    assert tool.check_version(f"stackemic-fastmcp-relay-v{version}") == []
    assert tool.check_version("stackemic-fastmcp-relay-v9.9.9") != []
    assert tool.check_version(f"v{version}") != []


def test_artifact_check_requires_one_wheel_for_each_platform_and_one_sdist(tmp_path: Path) -> None:
    tool = _tool()
    version = _relay_version()

    assert tool.check_artifacts(_dist(tmp_path, version), version) == []


@pytest.mark.parametrize("missing", _PLATFORM_TAGS)
def test_artifact_check_rejects_a_missing_platform(tmp_path: Path, missing: str) -> None:
    tool = _tool()
    version = _relay_version()
    tags = tuple(tag for tag in _PLATFORM_TAGS if tag != missing)

    errors = tool.check_artifacts(_dist(tmp_path, version, tags), version)

    assert len(errors) == 1 and "no wheel" in errors[0]


def test_artifact_check_rejects_an_unknown_platform_another_version_and_a_missing_sdist(
    tmp_path: Path,
) -> None:
    tool = _tool()
    version = _relay_version()
    dist = _dist(tmp_path, version, (*_PLATFORM_TAGS, "linux_x86_64"))

    assert any("linux_x86_64" in error for error in tool.check_artifacts(dist, version))
    assert tool.check_artifacts(_dist(tmp_path / "other", "9.9.9"), version) != []
    (dist / f"stackemic_fastmcp_relay-{version}.tar.gz").unlink()
    assert any("sdist" in error for error in tool.check_artifacts(dist, version))


def test_relay_release_workflow_builds_checks_and_publishes_prebuilt_wheels() -> None:
    workflow = _workflow("relay-release.yml")
    jobs = workflow["jobs"]

    assert workflow["on"] == {"push": {"tags": ["stackemic-fastmcp-relay-v*"]}}
    assert workflow["permissions"] == {}
    check_run = " ".join(str(step.get("run", "")) for step in jobs["check"]["steps"])
    assert 'tools/check_relay_release.py version --tag "$RELEASE_TAG"' in check_run
    assert "cargo test --locked" in check_run

    wheels = jobs["wheels"]
    assert wheels["needs"] == "check"
    assert {
        entry["target"]: (entry["os"], entry["manylinux"])
        for entry in wheels["strategy"]["matrix"]["include"]
    } == _TARGETS
    maturin = next(
        s for s in wheels["steps"] if str(s.get("uses", "")).startswith("PyO3/maturin-action@")
    )
    assert re.fullmatch(r"PyO3/maturin-action@[0-9a-f]{40}", maturin["uses"])
    assert maturin["with"]["working-directory"] == "packages/adapters/fastmcp/relay"
    assert maturin["with"]["args"] == "--release --locked --out dist"

    sdist = next(
        s
        for s in jobs["sdist"]["steps"]
        if str(s.get("uses", "")).startswith("PyO3/maturin-action@")
    )
    assert sdist["with"]["command"] == "sdist"

    publish = jobs["publish"]
    assert set(publish["needs"]) == {"wheels", "sdist"}
    assert publish["environment"] == "pypi"
    assert publish["permissions"] == {"contents": "read", "id-token": "write"}
    publish_run = " ".join(str(step.get("run", "")) for step in publish["steps"])
    assert (
        'tools/check_relay_release.py artifacts --dist dist --version "$RELAY_VERSION"'
        in publish_run
    )
    uploader = next(
        s
        for s in publish["steps"]
        if str(s.get("uses", "")).startswith("pypa/gh-action-pypi-publish@")
    )
    assert re.fullmatch(r"pypa/gh-action-pypi-publish@[0-9a-f]{40}", uploader["uses"])
    assert uploader["with"]["packages-dir"] == "dist"


def test_stackemic_release_train_does_not_build_or_version_the_relay() -> None:
    release = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
    tracker = json.loads((ROOT / ".docsdoc.json").read_text(encoding="utf-8"))["workflow"][
        "version_tracker"
    ]
    packages = (ROOT / "tools/check_release_packages.py").read_text(encoding="utf-8")
    versions = (ROOT / "tools/check_release_versions.py").read_text(encoding="utf-8")

    assert "fastmcp/relay" not in release
    assert "stackemic-fastmcp-relay==" not in release
    assert "fastmcp/relay" not in json.dumps(tracker)
    built = packages.split("PACKAGE_ROOTS = [", 1)[1].split("]", 1)[0]
    assert "fastmcp/relay" not in built
    assert "fastmcp/relay" not in versions


def test_release_guide_names_the_relay_range_of_the_adapter() -> None:
    adapter = tomllib.loads(
        (ROOT / "packages/adapters/fastmcp/pyproject.toml").read_text(encoding="utf-8")
    )
    (relay,) = [
        item
        for item in adapter["project"]["dependencies"]
        if item.startswith("stackemic-fastmcp-relay")
    ]
    guide = (ROOT / "docs/developer/03-operations/02-releasing.md").read_text(encoding="utf-8")

    assert f"`{relay.partition(';')[0].strip()}`" in guide
