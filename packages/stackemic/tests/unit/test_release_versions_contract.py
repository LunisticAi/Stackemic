from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest

from tools import check_release_versions, sync_release_versions

ROOT = Path(__file__).resolve().parents[4]
VERSION = (ROOT / "version.txt").read_text(encoding="utf-8").strip()


def _workspace_projects() -> set[str]:
    """Every published Python project of the workspace that follows the Stackemic version."""
    members = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["uv"][
        "workspace"
    ]["members"]
    projects = set()
    for member in members:
        for path in ROOT.glob(f"{member}/pyproject.toml"):
            name = tomllib.loads(path.read_text(encoding="utf-8"))["project"]["name"]
            if name not in check_release_versions.OWN_RELEASE_LINES:
                projects.add(path.relative_to(ROOT).as_posix())
    return {project for project in projects if project.startswith("packages/")}


def test_docsdoc_sets_the_version_of_the_complete_release_train() -> None:
    workflow = json.loads((ROOT / ".docsdoc.json").read_text(encoding="utf-8"))["workflow"]
    tracker = workflow["version_tracker"]
    assert tracker["enabled"] is True
    assert tracker["source"] == "version.txt"
    # The default tag pattern reads v1.2.3, the tag that starts release.yml.
    assert "version_policy" not in workflow

    # `docsdoc bump` writes these files. tools/sync_release_versions.py writes the package locks.
    manifests = {
        name for name in check_release_versions.JSON_VERSION_FILES if name.endswith("package.json")
    }
    sources = [entry["source"] for entry in tracker["files"]]
    assert len(sources) == len(set(sources))
    assert set(sources) == {
        "packages/stackemic/src/stackemic/version.py",
        *_workspace_projects(),
        *manifests,
    }
    assert set(check_release_versions.PYTHON_VERSION_FILES) == _workspace_projects()

    for entry in (tracker, *tracker["files"]):
        text = (ROOT / entry["source"]).read_text(encoding="utf-8")
        match = re.search(entry["pattern"], text, re.MULTILINE)
        assert match is not None and match.group(1) == VERSION, entry["source"]


@pytest.fixture
def off_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("RELEASE_TAG", "GITHUB_REF_NAME", "GITHUB_REF_TYPE"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.usefixtures("off_tag")
def test_release_version_check_reads_only_a_tag_as_a_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GitHub sets GITHUB_REF_NAME also for a branch and for a pull request."""

    for name in ("main", "12/merge"):
        monkeypatch.setenv("GITHUB_REF_TYPE", "branch")
        monkeypatch.setenv("GITHUB_REF_NAME", name)
        assert check_release_versions.main() == 0

    monkeypatch.setenv("GITHUB_REF_TYPE", "tag")
    monkeypatch.setenv("GITHUB_REF_NAME", f"v{VERSION}")
    assert check_release_versions.main() == 0
    monkeypatch.setenv("GITHUB_REF_NAME", "v99.0.0")
    assert check_release_versions.main() == 1


@pytest.mark.usefixtures("off_tag")
def test_a_release_tag_needs_the_release_notes_of_its_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """release.yml publishes this file as the text of the GitHub Release."""

    monkeypatch.setattr(check_release_versions, "RELEASE_NOTES", tmp_path)
    assert check_release_versions.main() == 0

    monkeypatch.setenv("RELEASE_TAG", f"v{VERSION}")
    assert check_release_versions.main() == 1
    assert f"{VERSION}.md" in capsys.readouterr().err

    (tmp_path / f"{VERSION}.md").write_text(f"# Changes in {VERSION}\n", encoding="utf-8")
    assert check_release_versions.main() == 0


def test_adapter_documentation_follows_the_release_version() -> None:
    text = '{"distribution": "stackemic-core", "version_specifier": ">=0.3,<0.4"}'
    assert sync_release_versions.documentation_text(text, "0.4.1") == text.replace(
        ">=0.3,<0.4", ">=0.4,<0.5"
    )
    assert check_release_versions._outdated_documentation_requirements(VERSION) == []
    assert len(check_release_versions._outdated_documentation_requirements("99.1.0")) == 6


def test_release_version_check_requires_the_exact_internal_release_line(
    tmp_path: Path,
) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        """
[project]
name = "example"
version = "0.3.0"
dependencies = [
  "stackemic>=0.2,<0.5",
  "stackemic-fastmcp @ https://example.invalid/fastmcp.whl",
]
""".strip()
        + "\n",
        encoding="utf-8",
    )

    assert check_release_versions._incompatible_internal_requirements(
        pyproject,
        "0.3.0",
    ) == [
        "stackemic<0.5,>=0.2",
        "stackemic-fastmcp @ https://example.invalid/fastmcp.whl",
    ]


def test_python_e2e_gate_builds_the_javascript_client_first() -> None:
    root = Path(__file__).resolve().parents[4]
    makefile = (root / "Makefile").read_text(encoding="utf-8")

    assert re.search(
        r"^test-e2e: ensure-typescript-install ensure-typescript-build$",
        makefile,
        re.MULTILINE,
    )
    assert "cd $(TYPESCRIPT_DIR) && npm run build" in makefile
    assert "if [ ! -f $(TYPESCRIPT_DIR)/dist" not in makefile


def test_workspace_lock_versions_skip_editable_dependencies_outside_the_repository(
    tmp_path: Path,
) -> None:
    """A path source such as ``../setmyvibe`` is editable in uv.lock but is not a release
    package of this repository, so its version never has to match."""
    lock = tmp_path / "uv.lock"
    lock.write_text(
        "version = 1\n"
        '[[package]]\nname = "stackemic-core"\nversion = "0.3.0"\n'
        'source = { editable = "packages/stackemic" }\n'
        '[[package]]\nname = "setmyvibe"\nversion = "0.1.0"\n'
        'source = { editable = "../setmyvibe" }\n'
        '[[package]]\nname = "rich"\nversion = "15.0.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
    )
    assert check_release_versions._workspace_lock_versions(lock) == {"stackemic-core": "0.3.0"}


def test_the_relay_release_line_stays_out_of_the_stackemic_version_check(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text(
        'version = 1\n\n[[package]]\nname = "stackemic-core"\nversion = "0.3.0"\n'
        'source = { editable = "packages/stackemic" }\n\n'
        '[[package]]\nname = "stackemic-fastmcp-relay"\nversion = "1.0.0"\n'
        'source = { editable = "packages/adapters/fastmcp/relay" }\n'
    )
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[project]\nname = "x"\nversion = "0.3.0"\n'
        'dependencies = ["stackemic-core>=0.3,<0.4", "stackemic-fastmcp-relay>=1,<2"]\n'
    )

    assert check_release_versions.OWN_RELEASE_LINES == frozenset({"stackemic-fastmcp-relay"})
    assert check_release_versions._workspace_lock_versions(lock) == {"stackemic-core": "0.3.0"}
    assert check_release_versions._incompatible_internal_requirements(pyproject, "0.3.0") == []


def test_internal_requirements_follow_the_release_version() -> None:
    text = (
        'dependencies = ["stackemic-core[setup]==0.3.0", "stackemic-fastapi>=0.3,<0.4", '
        '"stackemic-fastmcp-relay>=2,<3", "httpx>=0.28.1,<1"]\n'
    )
    assert sync_release_versions.python_text(text, "0.4.1") == (
        'dependencies = ["stackemic-core[setup]==0.4.1", "stackemic-fastapi>=0.4,<0.5", '
        '"stackemic-fastmcp-relay>=2,<3", "httpx>=0.28.1,<1"]\n'
    )
    package = '{"peerDependencies": {"@lunisticai/stackemic": "0.3.0", "react": "19.0.0"}}'
    assert sync_release_versions.package_text(package, "0.4.1") == package.replace("0.3.0", "0.4.1")


def test_other_packages_of_the_npm_scope_keep_their_own_version() -> None:
    package = (
        '{"dependencies": {"@lunisticai/ui": "0.3.0", "@lunisticai/stackemic-webmcp": "0.3.0"}}'
    )
    expected = package.replace('webmcp": "0.3.0"', 'webmcp": "0.4.1"')

    assert sync_release_versions.package_text(package, "0.4.1") == expected
    lock = json.loads(sync_release_versions.package_lock_text(package, "0.4.1"))
    assert lock == json.loads(expected)


def test_the_lock_file_follows_the_release_version() -> None:
    """``uv lock`` cannot run in a linked worktree: setmyvibe names ``../Stackemic``."""

    def lock(version: str) -> str:
        return (
            f'version = 1\n\n[[package]]\nname = "stackemic-core"\nversion = "{version}"\n'
            'source = { editable = "packages/stackemic" }\n\n'
            '[[package]]\nname = "stackemic-fastmcp-relay"\nversion = "2.0.0"\n'
            'source = { editable = "packages/adapters/fastmcp/relay" }\n\n'
            '[[package]]\nname = "setmyvibe"\nversion = "0.3.4"\n'
            'source = { editable = "../setmyvibe" }\n\n'
            '[[package]]\nname = "rich"\nversion = "0.3.0"\n'
            'source = { registry = "https://pypi.org/simple" }\n'
        )

    assert sync_release_versions.lock_text(lock("0.3.0"), "0.4.1") == lock("0.4.1")
    text = (ROOT / "uv.lock").read_text(encoding="utf-8")
    assert sync_release_versions.lock_text(text, VERSION) == text
    moved = tomllib.loads(sync_release_versions.lock_text(text, "9.8.7"))["package"]
    expected = check_release_versions._workspace_lock_versions(ROOT / "uv.lock")
    assert {p["name"] for p in moved if p.get("version") == "9.8.7"} == set(expected)


def test_every_package_lock_follows_the_release_version() -> None:
    """The VS Code extension has the name ``stackemic``, without the npm scope."""

    for name in check_release_versions.JSON_VERSION_FILES:
        if name.endswith("package-lock.json"):
            text = (ROOT / name).read_text(encoding="utf-8")
            moved = json.loads(sync_release_versions.package_lock_text(text, "9.8.7"))
            assert moved["version"] == moved["packages"][""]["version"] == "9.8.7", name


def test_release_sync_needs_no_project_environment() -> None:
    """The merge script runs it in a worktree, where ``uv run`` and ``uv lock`` fail."""

    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    recipe = makefile.split("\nrelease-sync:\n", 1)[1].split("\n\n", 1)[0]
    assert recipe.splitlines() == [
        "\tpython3 tools/sync_release_versions.py",
        "\tpython3 tools/sync_packaged_skills.py",
    ]


def test_internal_requirements_are_synchronized_with_version_txt() -> None:
    version = (ROOT / "version.txt").read_text(encoding="utf-8").strip()
    files = [ROOT / path for path in _workspace_projects()]
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert sync_release_versions.python_text(text, version) == text, path
    for name in check_release_versions.JSON_VERSION_FILES:
        text = (ROOT / name).read_text(encoding="utf-8")
        lock = name.endswith("package-lock.json")
        writer = (
            sync_release_versions.package_lock_text if lock else sync_release_versions.package_text
        )
        assert writer(text, version) == text, name
