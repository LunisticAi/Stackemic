from __future__ import annotations

import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from stackemic.packaging.distributions import release_line_specifier

RELEASE_LINE = release_line_specifier()

ROOT = Path(__file__).resolve().parents[4]


def _load(path):
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _projects():
    config = _load(ROOT / "pyproject.toml")
    projects = {}
    for pattern in config["tool"]["uv"]["workspace"]["members"]:
        for directory in ROOT.glob(pattern):
            manifest = directory / "pyproject.toml"
            if not manifest.is_file():
                continue
            project = _load(manifest)["project"]
            name = canonicalize_name(project["name"])
            assert name not in projects, f"Duplicate workspace distribution: {name}"
            projects[name] = project
    return projects


def _requirements(project, *, include_extras=False):
    values = list(project.get("dependencies", ()))
    if include_extras:
        for extra in project.get("optional-dependencies", {}).values():
            values.extend(extra)
    return [Requirement(value) for value in values]


def test_installation_has_distinct_same_release_core_standard_extensions_and_orbits():
    projects = _projects()
    standard_extensions = {
        "stackemic-audit",
        "stackemic-events",
        "stackemic-logging",
        "stackemic-middleware",
        "stackemic-ratelimit",
        "stackemic-soft-delete",
        "stackemic-timestamps",
        "stackemic-commands",
        "stackemic-files",
        "stackemic-git",
        "stackemic-projects",
    }
    expected = {"stackemic", "stackemic-core", *standard_extensions}
    assert expected <= projects.keys(), f"Missing distributions: {expected - projects.keys()}"
    version = projects["stackemic-core"]["version"]
    assert projects["stackemic"]["version"] == version
    assert {projects[name]["version"] for name in standard_extensions} == {version}

    requirements = {
        canonicalize_name(requirement.name): requirement
        for requirement in _requirements(projects["stackemic"])
    }
    assert requirements.keys() == {"stackemic-core", *standard_extensions}
    for requirement in requirements.values():
        assert str(requirement.specifier) == f"=={version}"
        assert requirement.url is None


# Native programs that an adapter requires; they ship a binary and import no Python.
_NATIVE_DISTRIBUTIONS = {"stackemic-fastmcp-relay"}

# Standalone services: they import no Stackemic package.
_STANDALONE_DISTRIBUTIONS = {"stackemic-push-relay"}


def test_plugins_depend_on_core_without_requiring_the_installation_package():
    projects = _projects()
    plugin_names = {
        name
        for name in projects
        if name.startswith("stackemic-")
        and name
        not in {
            "stackemic",
            "stackemic-core",
            *_NATIVE_DISTRIBUTIONS,
            *_STANDALONE_DISTRIBUTIONS,
        }
    }
    for plugin_name in plugin_names:
        requirements = {
            canonicalize_name(requirement.name): requirement
            for requirement in _requirements(projects[plugin_name])
        }
        assert "stackemic-core" in requirements
        assert "stackemic" not in requirements
        assert str(requirements["stackemic-core"].specifier) in {
            f"=={projects['stackemic-core']['version']}",
            RELEASE_LINE,
            ",".join(reversed(RELEASE_LINE.split(","))),
        }


def test_published_dependency_graph_is_acyclic_including_optional_extras():
    projects = _projects()
    graph = {
        name: {
            canonicalize_name(requirement.name)
            for requirement in _requirements(project, include_extras=True)
            if canonicalize_name(requirement.name) in projects
        }
        for name, project in projects.items()
    }
    complete = set()

    def visit(name, ancestors):
        assert name not in ancestors, "Distribution dependency cycle: " + " -> ".join(
            (*ancestors, name)
        )
        if name in complete:
            return
        for dependency in sorted(graph[name]):
            visit(dependency, (*ancestors, name))
        complete.add(name)

    for name in sorted(graph):
        visit(name, ())


def test_core_has_no_published_dependency_on_concrete_extensions():
    projects = _projects()
    assert "stackemic-core" in projects
    local_dependencies = {
        canonicalize_name(requirement.name)
        for requirement in _requirements(projects["stackemic-core"], include_extras=True)
        if canonicalize_name(requirement.name) in projects
    }
    assert local_dependencies == set()
