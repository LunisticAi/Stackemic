from __future__ import annotations

import importlib.util
import inspect
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from .docsdoc_target import WEBSITE_CHANGELOG_OUTPUT_PATH, approved_website_output_path

ROOT = Path(__file__).resolve().parents[4]


def _checker():
    path = ROOT / "tools/check_docs_topology.py"
    spec = importlib.util.spec_from_file_location("check_docs_topology", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _runner():
    path = ROOT / "tools/run_docsdoc_local.py"
    spec = importlib.util.spec_from_file_location("run_docsdoc_local", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _source(title: str, *, headings: tuple[str, ...] = ()) -> str:
    sections = "\n".join(f"## {heading}\n\nContent." for heading in headings)
    return (
        "---\n"
        "paths:\n"
        '  - "./packages/example"\n'
        "user_facing:\n"
        "  section: test\n"
        "---\n\n"
        f"# {title}\n\n{sections}\n"
    )


@pytest.mark.parametrize(
    "family",
    (
        "start",
        "guides",
        "extension-concepts",
        "plugins",
        "adapters",
        "core",
        "composition",
        "dynamic",
        "vectors",
        "integrations",
        "architecture",
        "extensions",
        "schema",
        "production",
        "reference",
        "contributor",
    ),
)
def test_source_family(family: str) -> None:
    checker = _checker()

    assert checker.check_source_family(ROOT, family) == []


def test_central_capability_map() -> None:
    checker = _checker()
    central = ROOT / checker.SKILL_OWNER_TEMPLATES["stackemic"]
    body = next(
        body
        for skill, part, body in checker._skill_blocks(central)
        if skill == "stackemic" and part == "body"
    )
    specialist_ids = set(checker.EXPECTED_SKILLS) - {"stackemic"}

    assert len(specialist_ids) == 11
    for skill in sorted(specialist_ids):
        assert body.count(f"<skills.{skill} />") == 1
    for capability in (
        "Models and fields",
        "Relationships",
        "Validation and returns",
        "Endpoints, root verbs, and decorators",
        "Queries",
        "Collections",
        "Session and transactions",
        "Services and capabilities",
        "Static composition",
        "Constellations",
        "Orbits",
        "Child applications",
        "Plugins",
        "Adapters",
        "Python and TypeScript clients",
        "MCP, CLI, and WebMCP",
        "Streaming and WebSockets",
        "File uploads",
        "Factories and Artefacts",
        "Vectors",
        "Durable jobs, scheduled jobs, and watchers",
        "Security",
        "Schema lifecycle",
        "Production",
        "DevTools and editor tooling",
    ):
        assert f"- {capability} " in central.read_text(encoding="utf-8")


def test_skill_source_ownership() -> None:
    assert _checker().check_skill_sources(ROOT) == []


def test_publication_routing_in_separate_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "trees" / "stackemic"
    config_path = checkout / ".docsdoc.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text((ROOT / ".docsdoc.json").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", checkout)

    test_publication_routing()


def test_publication_routing() -> None:
    config = json.loads((ROOT / ".docsdoc.json").read_text(encoding="utf-8"))

    assert config["templates"]["active"] == "user/00-overview/01-index"
    assert config["outputs"]["codebase"] == ["AGENTS.md"]
    assert len(config["outputs"]["docs"]) == 3
    website_path = approved_website_output_path(config["outputs"]["docs"][1]["path"])
    assert config["outputs"]["docs"] == [
        {
            "path": "docs",
            "format": "md",
            "mdx_components": False,
            "lanes": ["user_facing", "developer_facing", "changelog"],
            "route": {
                "base_prefix": None,
                "directory": "{lane.dir}/{template_lane_parent}",
                "filename": "{template_name}.{ext}",
            },
            "frontmatter": {"enabled": False, "fields": {}},
        },
        {
            "path": website_path,
            "format": "mdx",
            "mdx_components": True,
            "publication": {
                "enabled": True,
                "id": "stackemic-docs-v{docs_version}-en",
                "locale": "en",
                "route_path": "/docs/v{docs_version}/{output.slug_path}/",
                "delivery": {"branch": "main", "remote": "origin", "source_branch": "main"},
            },
            "lanes": ["user_facing", "developer_facing"],
            "route": {
                "base_prefix": None,
                "directory": "{lane.website_prefix}{template_lane_parent}",
                "filename": "{template_name}.{ext}",
            },
            "frontmatter": {
                "enabled": True,
                "fields": {
                    "type": "docs",
                    "docsVersion": "v{docs_version}",
                    "section": "{lane.section}",
                    "title": "{lane.title}",
                    "sidebarTitle": "{lane.title}",
                    "translationId": "{lane.translation_id}-v{docs_version}",
                    "status": "published",
                },
            },
        },
        {
            "path": WEBSITE_CHANGELOG_OUTPUT_PATH,
            "format": "mdx",
            "mdx_components": True,
            "publication": {
                "enabled": True,
                "id": "stackemic-changelog-en",
                "locale": "en",
                # output.path_stem keeps "0.3.0"; output.slug_path would drop the leading "0.".
                "route_path": "/changelog/{output.path_stem}/",
                "delivery": {"branch": "main", "remote": "origin", "source_branch": "main"},
            },
            "lanes": ["changelog"],
            # "." writes 0.3.0.mdx at the folder root, not below releases/.
            "route": {"base_prefix": None, "directory": ".", "filename": "{template_name}.{ext}"},
            "frontmatter": {
                "enabled": True,
                "fields": {
                    "type": "changelog",
                    "title": "{lane.title}",
                    "version": "{template.name}",
                    "translationId": "stackemic-changelog-{template.name}",
                    "status": "published",
                },
            },
        },
    ]
    assert {
        lane: config["workflow"]["lanes"][lane]["template_dir"]
        for lane in ("user_facing", "developer_facing")
    } == {"user_facing": "user", "developer_facing": "developer"}


def test_website_preview_target_mirrors_published_website_output() -> None:
    """The preview target reproduces the published Website output exactly,
    except for the in-repository path."""

    config = json.loads((ROOT / ".docsdoc.json").read_text(encoding="utf-8"))
    website = next(target for target in config["outputs"]["docs"] if target["path"] != "docs")
    runner = _runner()

    preview = runner._website_preview_target("build/website-preview/docs")

    expected = {key: value for key, value in website.items() if key != "publication"}
    assert preview == {**expected, "path": "build/website-preview/docs/v{docs_version}"}


def test_website_preview_environment_confines_preview_to_repository(tmp_path: Path) -> None:
    runner = _runner()
    runner.ROOT = tmp_path

    environment = runner._website_preview_environment("preview/docs")

    assert environment["DOCSDOC_ADDITIONAL_DOCS_TARGETS_JSON"] == json.dumps(
        [runner._website_preview_target("preview/docs")]
    )
    assert (tmp_path / "preview/docs").is_dir()


def test_website_preview_environment_rejects_paths_outside_repository(tmp_path: Path) -> None:
    runner = _runner()
    runner.ROOT = tmp_path
    outside = tmp_path.parent / "outside-website"

    with pytest.raises(RuntimeError, match="inside the repository"):
        runner._website_preview_environment(str(outside))
    with pytest.raises(RuntimeError, match="inside the repository"):
        runner._website_preview_environment("../outside-website")

    assert not outside.exists()


def test_runner_state_directory_stays_inside_repository(tmp_path: Path) -> None:
    runner = _runner()
    runner.ROOT = tmp_path

    state = runner._state_directory()

    assert state == tmp_path / ".venv-docsdoc/state"
    assert state.is_relative_to(tmp_path)


def test_runner_keeps_skill_install_records_inside_tool_state(tmp_path: Path) -> None:
    """Docsdoc installs skills through setmyvibe, whose records default to the account folders."""

    runner = _runner()
    runner.ROOT = tmp_path

    environment = runner._tool_environment({"DOCSDOC_EXTRA": "kept"})
    # The private state has no approval record, and the command only writes inside the repository.
    assert environment.pop("DOCSDOC_ALLOW_HOOKS") == "true"

    assert environment.pop("DOCSDOC_EXTRA") == "kept"
    assert set(environment) == {
        "SETMYVIBE_CONFIG_DIR",
        "SETMYVIBE_DATA_DIR",
        "SETMYVIBE_STATE_DIR",
    }
    for value in environment.values():
        assert Path(value).is_relative_to(tmp_path / ".venv-docsdoc/state")


def test_configured_docs_output_roots_authorize_only_declared_publishing_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Effect authorization covers the repository plus exactly the publishing
    destinations declared by .docsdoc.json (never dropped, never widened).
    A linked worktree gets the destination of its main checkout."""

    main = tmp_path / "Stackemic"
    worktree = main / "trees" / "change"
    main.mkdir()
    for name in (".docsdoc.json", "version.txt"):
        shutil.copy(ROOT / name, main / name)
    git = ["git", "-C", str(main), "-c", "user.name=Test", "-c", "user.email=test@example.com"]
    subprocess.run([*git, "init", "--quiet"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "--quiet", "-m", "test: start"], check=True)
    subprocess.run([*git, "worktree", "add", "--quiet", str(worktree)], check=True)
    version = re.match(r"0\.\d+|[1-9]\d*", (ROOT / "version.txt").read_text("utf-8"))
    assert version is not None
    website = tmp_path / "Website/sites/stackemic/content/pages/en/docs" / f"v{version.group()}"
    changelog = tmp_path / "Website/sites/stackemic/content/pages/en/changelog"
    runner = _runner()

    for checkout in (main, worktree):
        monkeypatch.setattr(runner, "ROOT", checkout)
        assert runner._configured_docs_output_roots() == (
            str(website.resolve()),
            str(changelog.resolve()),
        )


def test_result_confinement_guard_rejects_changes_outside_repository() -> None:
    runner = _runner()

    runner._assert_result_confined(
        {
            "docs": {
                "summary": {"update": 1},
                "changes": [{"action": "update", "path": str(ROOT / "docs/user/example.md")}],
            }
        }
    )

    with pytest.raises(RuntimeError, match="outside the repository"):
        runner._assert_result_confined(
            {
                "docs": {
                    "summary": {"update": 1},
                    "changes": [
                        {"action": "update", "path": str(ROOT.parent / "Website/escape.md")}
                    ],
                }
            }
        )
    with pytest.raises(RuntimeError, match="outside the repository"):
        runner._assert_result_confined(
            {"docs": {"summary": {}, "changes": [{"action": "create", "path": ""}]}}
        )


def test_runner_confines_dispatch_effects_to_project() -> None:
    """Every dispatch runs with output_scope="project" (pinned Docsdoc skips
    configured outputs outside the project root while planning), the effect
    boundary is the repository plus the declared publishing destinations, and
    every real dispatch checks the dry-run plan — the only payload carrying
    change paths — for confinement before materializing anything."""

    runner = _runner()

    main_source = inspect.getsource(runner.main)
    assert 'output_scope="project"' in main_source
    assert "_assert_result_confined(plan)" in main_source
    assert "_assert_result_confined(result)" in main_source
    assert main_source.index("_assert_result_confined(plan)") < main_source.index("dry_run=False")
    application_source = inspect.getsource(runner._application)
    assert (
        "allowed_effect_roots=(str(ROOT), *_configured_docs_output_roots())" in application_source
    )


def test_root_agent_file_receives_docsdoc_policy() -> None:
    content = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert content.count("<!-- docsdoc:docs-policy:start -->") == 1
    assert content.count("<!-- docsdoc:docs-policy:end -->") == 1
    assert "`<CodeBase>` and `<Skill>` blocks wrap docs text in place" in content
    assert "Declare each skill once under the template frontmatter key `skills`" in content


def test_skill_markdown_references_resolve() -> None:
    link_pattern = re.compile(r"\]\((../../../docs/[^)]+)\)")
    skill_files = sorted((ROOT / ".agents/skills").glob("*/SKILL.md"))
    assert len(skill_files) == len(_checker().EXPECTED_SKILLS)
    for skill_file in skill_files:
        for target in link_pattern.findall(skill_file.read_text(encoding="utf-8")):
            target_path, _separator, _fragment = target.partition("#")
            resolved = (skill_file.parent / target_path).resolve()
            assert resolved.is_relative_to(ROOT / "docs")
            assert resolved.is_file(), f"{skill_file}: missing {target}"


def test_generated_document_routes() -> None:
    checker = _checker()

    assert checker.check_document_outputs(ROOT) == []


def test_user_category_coverage_and_metadata() -> None:
    checker = _checker()
    assert checker.USER_CATEGORIES == {
        "00-overview": ("overview", 0),
        "01-start": ("start", 1),
        "02-tutorial": ("tutorial", 2),
        "03-guides": ("guides", 3),
        "04-basics": ("basics", 4),
        "05-composition": ("composition", 5),
        "06-capabilities": ("capabilities", 6),
        "07-plugins": ("plugins", 7),
        "08-adapters": ("adapters", 8),
        "09-operate": ("operations", 9),
        "10-reference": ("reference", 10),
    }
    assert checker.check_user_categories(ROOT) == []


def test_extension_catalog_uses_one_blueprint_and_separate_sections() -> None:
    """Every extension package has exactly one blueprint-bound public page."""

    config = json.loads((ROOT / ".docsdoc.json").read_text(encoding="utf-8"))
    blueprint = config["blueprints"]["extension-package"]
    assert blueprint["source"] == "blueprints/extension-package.mdx"
    assert (ROOT / ".docsdoc" / blueprint["source"]).is_file()

    packages = {
        "./" + path.parent.relative_to(ROOT).as_posix()
        for group in ("plugins", "adapters")
        for path in (ROOT / "packages" / group).glob("*/pyproject.toml")
    }
    templates = ROOT / ".docsdoc/templates/user"
    owners: dict[str, list[Path]] = {package: [] for package in packages}
    for template in templates.rglob("*.mdx"):
        text = template.read_text(encoding="utf-8")
        frontmatter = text.split("---", 2)[1]
        match = re.search(r"(?m)^- (\./packages/(?:plugins|adapters)/[^/\n]+)$", frontmatter)
        if match and match.group(1) in owners and "blueprint: extension-package" in frontmatter:
            owners[match.group(1)].append(template)
            expected = "07-plugins" if "/plugins/" in match.group(1) else "08-adapters"
            assert template.relative_to(templates).parts[0] == expected
    assert all(len(paths) == 1 for paths in owners.values()), owners

    overview = (ROOT / ".docsdoc/templates/user/00-overview/01-index.mdx").read_text(
        encoding="utf-8"
    )
    assert "<templates.user.07-plugins." in overview
    assert "<templates.user.08-adapters." in overview
    assert "<templates.user.06-capabilities." in overview
    assert not (templates / "05-functionalities").exists()
    for template in (templates / "06-capabilities").glob("*.mdx"):
        assert "blueprint: extension-package" not in template.read_text(encoding="utf-8")


def test_extension_catalogs_are_implementation_only() -> None:
    checker = _checker()
    assert checker.check_implementation_catalogs(ROOT) == []
    for directory in ("07-plugins", "08-adapters"):
        for template in (ROOT / ".docsdoc/templates/user" / directory).glob("*.mdx"):
            frontmatter = template.read_text(encoding="utf-8").split("---", 2)[1]
            assert "blueprint: extension-package" in frontmatter


@pytest.mark.parametrize("directory", ("07-plugins", "08-adapters"))
def test_implementation_only_catalog_rejects_generic_page(tmp_path: Path, directory: str) -> None:
    checker = _checker()
    _write(tmp_path / f".docsdoc/templates/user/{directory}/01-generic.mdx", _source("Generic"))
    assert any(
        "implementation-only catalog" in failure
        for failure in checker.check_implementation_catalogs(tmp_path)
    )


def test_implementation_only_catalog_requires_exactly_one_page_per_package(tmp_path: Path) -> None:
    checker = _checker()
    _write(tmp_path / "packages/plugins/example/pyproject.toml", "[project]\nname = 'example'\n")
    source = (
        _source("Example")
        .replace('  - "./packages/example"', '  - "./packages/plugins/example"')
        .replace("user_facing:\n", "blueprint: extension-package\nuser_facing:\n")
    )
    assert any(
        "exactly one page" in failure for failure in checker.check_implementation_catalogs(tmp_path)
    )
    _write(tmp_path / ".docsdoc/templates/user/07-plugins/01-example.mdx", source)
    assert checker.check_implementation_catalogs(tmp_path) == []
    _write(tmp_path / ".docsdoc/templates/user/07-plugins/02-copy.mdx", source)
    assert any(
        "exactly one page" in failure for failure in checker.check_implementation_catalogs(tmp_path)
    )


def test_implementation_only_catalog_rejects_package_from_other_family(tmp_path: Path) -> None:
    checker = _checker()
    _write(tmp_path / "packages/plugins/example/pyproject.toml", "[project]\nname = 'example'\n")
    source = (
        _source("Example")
        .replace('  - "./packages/example"', '  - "./packages/plugins/example"')
        .replace("user_facing:\n", "blueprint: extension-package\nuser_facing:\n")
    )
    _write(tmp_path / ".docsdoc/templates/user/08-adapters/01-example.mdx", source)
    assert any(
        "owner from packages/adapters" in failure
        for failure in checker.check_implementation_catalogs(tmp_path)
    )


def test_basics_start_with_stack_and_generic_extensions_live_in_capabilities() -> None:
    basics = ROOT / ".docsdoc/templates/user/04-basics"
    stack = basics / "00-stacks.mdx"
    assert stack.is_file()
    assert sorted(basics.glob("*.mdx"))[0] == stack
    assert "\n# Stack\n" in stack.read_text(encoding="utf-8")
    for filename, title, old_filename, order in (
        ("00-plugins.mdx", "Plugins", "08-plugins.mdx", 0),
        ("01-adapters.mdx", "Adapters", "09-adapters.mdx", 1),
    ):
        text = (ROOT / ".docsdoc/templates/user/06-capabilities" / filename).read_text(
            encoding="utf-8"
        )
        assert f"\n# {title}\n" in text
        assert "  section: capabilities\n" in text
        assert "  section_order: 6\n" in text
        assert f"  order: {order}\n" in text
        assert "blueprint: extension-package" not in text
        assert not (basics / old_filename).exists()
    capabilities = ROOT / ".docsdoc/templates/user/06-capabilities"
    assert [p.name for p in sorted(capabilities.glob("*.mdx"))[:2]] == [
        "00-plugins.mdx",
        "01-adapters.mdx",
    ]
    for template in capabilities.glob("*.mdx"):
        if template.name in {"00-plugins.mdx", "01-adapters.mdx"}:
            continue
        frontmatter = template.read_text(encoding="utf-8").split("---", 2)[1]
        match = re.search(r"(?m)^  order: (\d+)$", frontmatter)
        assert match is not None and int(match.group(1)) > 1
    for directory, filenames in (
        (
            "03-guides",
            (
                "01-plugin-activation.mdx",
                "02-publish-endpoints.mdx",
            ),
        ),
        ("10-reference", ("14-adapter-outputs.mdx", "16-plugin-contracts.mdx")),
    ):
        for filename in filenames:
            assert (ROOT / ".docsdoc/templates/user" / directory / filename).is_file()


def test_capabilities_toc_starts_with_generic_plugins_and_adapters() -> None:
    templates = ROOT / ".docsdoc/templates/user/06-capabilities"
    orders = sorted(
        (
            int(re.search(r"(?m)^  order: (\d+)$", path.read_text(encoding="utf-8")).group(1)),
            path.stem,
        )
        for path in templates.glob("*.mdx")
    )
    assert [stem for _order, stem in orders[:2]] == ["00-plugins", "01-adapters"]


def test_adapter_contract_and_contributor_navigation_have_distinct_homes() -> None:
    reference = ROOT / ".docsdoc/templates/user/10-reference/14-adapter-outputs.mdx"
    assert reference.is_file()
    for template in (ROOT / ".docsdoc/templates/developer").rglob("*.mdx"):
        frontmatter = template.read_text(encoding="utf-8").split("---", 2)[1]
        assert "website_prefix: 11-contributor/" in frontmatter
        assert re.search(
            r"(?m)^  section: contributor-(overview|architecture|extensions|operations)$",
            frontmatter,
        )
        assert re.search(r"(?m)^  section_order: 1[1-4]$", frontmatter)


def test_runtime_tools_page_routes_through_operations() -> None:
    """The Task 2 lane move: runtime tools navigate as Operations, not Tools."""

    template = ROOT / ".docsdoc/templates/user/09-operate/09-runtime-tools.mdx"
    assert template.is_file()
    text = template.read_text(encoding="utf-8")
    assert re.search(r"^\s*section:\s*operations\s*$", text, re.MULTILINE)
    assert "section: functionalities" not in text

    retired_template = (
        ROOT / ".docsdoc/templates/user/05-functionalities/05-tools/02-runtime-tools.mdx"
    )
    assert not retired_template.exists()
    retired_output = ROOT / ("docs/user/05-functionalities/05-tools/02-runtime-tools.md")
    assert not retired_output.exists()
    assert (ROOT / "docs/user/09-operate/09-runtime-tools.md").is_file()

    stale_template_ref = "05-functionalities.05-tools.02-runtime-tools"
    stale_link = "05-functionalities/05-tools/02-runtime-tools.md"
    offenders = [
        str(path.relative_to(ROOT))
        for base in (ROOT / ".docsdoc/templates", ROOT / "docs/user")
        for path in base.rglob("*")
        if path.is_file()
        and (
            stale_template_ref in path.read_text(encoding="utf-8")
            or stale_link in path.read_text(encoding="utf-8")
        )
    ]
    assert offenders == []


def test_reference_lane_is_registered_and_navigable() -> None:
    """The Reference lane is a real navigation category wired into the overview."""

    checker = _checker()
    reference_paths = checker.SOURCE_FAMILIES["reference"]
    assert len(reference_paths) == 15
    assert all(path.startswith(".docsdoc/templates/user/10-reference/") for path in reference_paths)
    assert checker.USER_CATEGORIES["10-reference"] == ("reference", 10)

    overview = (ROOT / ".docsdoc/templates/user/00-overview/01-index.mdx").read_text(
        encoding="utf-8"
    )
    assert "<templates.user.10-reference.01-stackemic-constructor />" in overview

    generated_toc_entry = ROOT / "docs/user/10-reference/01-stackemic-constructor.md"
    assert generated_toc_entry.is_file()


def test_user_overview_stays_a_short_reader_entry() -> None:
    """The user overview orients readers; agent skill text lives in its own page."""

    checker = _checker()
    overview_path = ".docsdoc/templates/user/00-overview/01-index.mdx"
    overview = (ROOT / overview_path).read_text(encoding="utf-8")
    body = checker._strip_frontmatter(overview)

    assert "<Skill" not in body
    assert 1 <= body.count("```python") <= 2, "one small application, and the code that calls it"
    assert "title: Why Stackemic" in checker._frontmatter(overview)
    assert re.search(r"(?m)^# Why Stackemic$", body)
    assert "skills:" not in checker._frontmatter(overview)
    generated = (ROOT / "docs/user/00-overview/01-index.md").read_text(encoding="utf-8")
    generated_prose = re.sub(r"(?ms)^```.*?^```$", "", generated)
    assert len(generated_prose.split()) <= 1000
    assert len(re.findall(r"(?m)^- \[", generated)) == 0
    assert checker.SKILL_OWNER_TEMPLATES["stackemic"] != overview_path
    assert checker.SKILL_OWNER_TEMPLATES["stackemic"].startswith(".docsdoc/templates/developer/")
    assert ".toc />" not in body
    for entry in (
        "01-start.01-install",
        "02-tutorial.01-first-app",
        "03-guides.01-plugin-activation",
        "04-basics.00-stacks",
        "05-composition.02-stack-inheritance",
        "06-capabilities.00-plugins",
        "07-plugins.01-audit",
        "08-adapters.01-starlette",
        "09-operate.01-testing",
        "10-reference.01-stackemic-constructor",
    ):
        assert f"<templates.user.{entry} />" in body


def test_website_components_reach_only_the_website_output() -> None:
    """Website MDX keeps component tags; local Markdown keeps only their text."""

    config = json.loads((ROOT / ".docsdoc.json").read_text(encoding="utf-8"))
    local, website, changelog = config["outputs"]["docs"]
    assert local["mdx_components"] is False
    assert website["mdx_components"] is True
    assert changelog["mdx_components"] is True

    local_overview = (ROOT / "docs/user/00-overview/01-index.md").read_text(encoding="utf-8")
    prose = re.sub(r"(?ms)^```.*?^```$", "", local_overview)
    assert re.search(r"</?[A-Z][A-Za-z0-9._:-]*(?:\s[^>]*)?>", prose) is None
    assert "| Application graph |" in local_overview
    assert "Stackemic is experimental" in local_overview
    assert "not recommend it for production" in local_overview
    assert "more databases" in local_overview
    assert "ParallelCapabilityGraph" not in local_overview
    assert "SQLAlchemy" in local_overview
    assert "## What Stackemic handles for you" in local_overview
    assert "## Tooling for people and agents" in local_overview
    assert "stackemic init" in local_overview
    assert "01-start/01-install.md" in local_overview


def test_overview_feature_grid_matches_its_markdown_version() -> None:
    """Each website grid item also appears in the Markdown text between its tags."""

    overview = (ROOT / ".docsdoc/templates/user/00-overview/01-index.mdx").read_text(
        encoding="utf-8"
    )
    blocks = re.findall(r"(?s)<FeatureGrid\b(.*?)>(.*?)</FeatureGrid>", overview)
    assert len(blocks) == 2
    for attributes, markdown in blocks:
        titles = re.findall(r'title: "([^"]+)"', attributes)
        assert len(titles) >= 6
        for title in titles:
            assert f"**{title}.**" in markdown


def test_adapter_pages_are_named_after_their_library() -> None:
    """The Typer adapter page uses the library name, like the other adapter pages."""

    page = ROOT / ".docsdoc/templates/user/08-adapters/04-typer.mdx"
    text = page.read_text(encoding="utf-8")
    assert "  title: Typer\n" in text
    assert "\n# Typer\n" in text
    assert text.split("---", 2)[1].splitlines()[1:3] == ["paths:", "- ./packages/adapters/cli"]
    assert not (ROOT / ".docsdoc/templates/user/08-adapters/04-cli.mdx").exists()


@pytest.mark.parametrize(
    ("page", "module", "builder", "fields"),
    (
        (
            "04-typer",
            "cli.py",
            "api.typer.application",
            ("command", "output", "flags", "positional"),
        ),
        ("03-fastmcp", "mcp.py", "api.fastmcp.server", ("resource", "prompt", "tool", "mime_type")),
    ),
)
def test_adapter_pages_configure_the_export_module_and_dictionaries(
    page: str, module: str, builder: str, fields: tuple[str, ...]
) -> None:
    """Each adapter page shows its export module, entry point, and dictionary fields."""

    text = (ROOT / f".docsdoc/templates/user/08-adapters/{page}.mdx").read_text(encoding="utf-8")
    configure = text.split("## Configure {#configure}", 1)[1].split("## Verify {#verify}", 1)[0]
    assert f'title="{module} (generated)"' in configure
    assert "from app import api" in configure and builder in configure
    assert '[project.entry-points."stackemic.adapter-applications"]' in configure
    assert "### Endpoint dictionaries" in configure
    table = configure.split("### Endpoint dictionaries", 1)[1]
    for field in ("name", "description", "enabled", "access", "default", "hidden", *fields):
        assert f"`{field}`" in table, field
    assert "<templates.user.10-reference.13-endpoint-projections />" in table


@pytest.mark.parametrize("page", ("04-typer", "03-fastmcp"))
def test_adapter_page_reference_sections_exist(page: str) -> None:
    """Every reference section that an adapter page names is a real heading."""

    text = (ROOT / f".docsdoc/templates/user/08-adapters/{page}.mdx").read_text(encoding="utf-8")
    reference = (
        ROOT / ".docsdoc/templates/user/10-reference/13-endpoint-projections.mdx"
    ).read_text(encoding="utf-8")
    headings = {line.lstrip("#").strip() for line in reference.splitlines() if line.startswith("#")}
    rules = re.findall(
        r"Full\s+rules:\s*<templates\.user\.10-reference\.13-endpoint-projections />,\s*sections?\s+(.+?)\.\n",
        text,
        re.DOTALL,
    )
    assert len(rules) >= 5
    for clause in rules:
        names = re.findall(r'"([^"]+)"', " ".join(clause.split()))
        assert names, clause
        for name in names:
            assert name in headings, name


def test_iroh_page_shows_how_nodes_connect() -> None:
    """The Iroh page walks a reader from install to two connected nodes."""

    text = (ROOT / ".docsdoc/templates/user/08-adapters/08-iroh.mdx").read_text(encoding="utf-8")
    install = text.split("## Install {#install}", 1)[1].split("## Configure", 1)[0]
    assert "stackemic-core[network]" in install
    connect = text.split("## Connect nodes", 1)[1].split("## Verify {#verify}", 1)[0]
    for command in ("stackemic network init", "stackemic network invite", "stackemic network join"):
        assert command in connect, command
    assert "<templates.user.09-operate.10-node-network />" in connect
    verify = text.split("## Verify {#verify}", 1)[1].split("## Limits", 1)[0]
    assert "stackemic network status" in verify and "stackemic network members" in verify
    assert "self.network.nodes()" in verify
    assert "packages/adapters/iroh/tests" not in verify


def test_user_categories_reject_duplicate_assignment(monkeypatch) -> None:
    checker = _checker()
    monkeypatch.setitem(checker.SOURCE_FAMILIES, "duplicate", checker.SOURCE_FAMILIES["start"])
    assert any(
        "must be assigned to exactly one source family" in failure
        for failure in checker.check_user_categories(ROOT)
    )


def test_user_categories_reject_wrong_metadata_and_unassigned_page(tmp_path: Path) -> None:
    checker = _checker()
    _write(tmp_path / ".docsdoc/templates/user/04-basics/unassigned.mdx", _source("Wrong"))
    failures = checker.check_user_categories(tmp_path)
    assert any("missing source template" in failure for failure in failures)
    assert any("exactly one source family" in failure for failure in failures)
    assert any("expected user_facing.section: basics" in failure for failure in failures)
    assert any("expected user_facing.section_order: 4" in failure for failure in failures)


@pytest.mark.parametrize(
    ("relative", "page_headings"),
    (
        (
            ".docsdoc/templates/user/01-start/01-install.mdx",
            ("Install the package", "Create the first project with stackemic init"),
        ),
        (
            ".docsdoc/templates/user/04-basics/02-endpoints.mdx",
            ("Why endpoints own the root verbs", "Calling one endpoint from another"),
        ),
        (
            ".docsdoc/templates/user/05-composition/03-hybrid-stacks.mdx",
            ("Compose multiple models", "A complete cross-resource transaction"),
        ),
        (
            ".docsdoc/templates/user/09-operate/04-migrations-and-recovery.mdx",
            ("Prepare a migration manifest", "Apply and verify a backup"),
        ),
    ),
)
def test_page_specific_headings_pass(
    tmp_path: Path, relative: str, page_headings: tuple[str, ...]
) -> None:
    checker = _checker()
    family = next(name for name, paths in checker.SOURCE_FAMILIES.items() if relative in paths)
    for family_relative in checker.SOURCE_FAMILIES[family]:
        headings = page_headings if family_relative == relative else ()
        _write(tmp_path / family_relative, _source("Subject", headings=headings))

    assert checker.check_source_family(tmp_path, family) == []


def test_generic_headings_are_never_mandated(tmp_path: Path) -> None:
    checker = _checker()
    assert not hasattr(checker, "_required_headings")
    assert not hasattr(checker, "GUIDE_TEMPLATES")
    assert not hasattr(checker, "REFERENCE_TEMPLATES")
    for relative in (
        ".docsdoc/templates/user/02-tutorial/06-task-comments.mdx",
        ".docsdoc/templates/user/03-guides/01-plugin-activation.mdx",
        ".docsdoc/templates/user/04-basics/06-query-helpers.mdx",
    ):
        family = next(name for name, paths in checker.SOURCE_FAMILIES.items() if relative in paths)
        for family_relative in checker.SOURCE_FAMILIES[family]:
            _write(tmp_path / family_relative, _source("Subject"))
        failures = checker.check_source_family(tmp_path, family)
        assert not any("missing required heading" in failure for failure in failures)


@pytest.mark.parametrize(
    "category",
    (
        "03-capabilities",
        "04-design",
        "05-operate",
        "06-reference",
        "05-functionalities",
        "06-operate",
        "07-reference",
    ),
)
def test_stale_user_routes_rejected(tmp_path: Path, category: str) -> None:
    checker = _checker()
    stale = f"user/{category}/stale"
    _write(tmp_path / f".docsdoc/templates/{stale}.mdx", _source("Stale"))
    _write(tmp_path / f"docs/{stale}.md", "# Stale\n")
    assert any(
        "unexpected user category" in failure for failure in checker.check_user_categories(tmp_path)
    )
    (tmp_path / f".docsdoc/templates/{stale}.mdx").unlink()
    assert any(
        "unexpected generated documentation output" in failure
        for failure in checker.check_document_outputs(tmp_path)
    )


def test_retired_paths() -> None:
    retired_templates = ROOT / ".docsdoc/templates"
    for lane in ("01-user-facing", "02-developer-facing", "03-internal"):
        assert not (retired_templates / lane).exists()
    retired_ids = (
        "stackemic-setup",
        "stackemic-models-and-endpoints",
        "stackemic-advanced-app-architecture",
        "stackemic-dx-guardrails",
        "stackemic-complex-app-architecture",
    )
    for retired in retired_ids:
        assert not (ROOT / ".agents/skills" / retired).exists()
    assert not (ROOT / ".docsdoc/generated-docs").exists()
    assert not (ROOT / ".codex/skills/stackemic-setup").exists()
    assert not (ROOT / ".codex/skills/stackemic-models-and-endpoints").exists()
    assert not (ROOT / ".codex/skills/stackemic-dx-guardrails").exists()
    assert not (ROOT / ".codex/skills/stackemic-composition").exists()
    assert not (ROOT / ".codex/skills/stackemic-dynamic-stacks").exists()
    assert retired_ids


def test_active_links() -> None:
    forbidden = (
        "docs/getting-started/",
        "docs/clients/",
        "docs/runtime/",
        "docs/operations/",
        "docs/architecture/",
        "docs/user/04-adapters/",
        "user/05-functionalities/",
        "user/06-operate/",
        "user/07-reference/",
        "templates.user.05-functionalities.",
        "templates.user.06-operate.",
        "templates.user.07-reference.",
        "user/03-capabilities/",
        "user/04-design/",
        "user/05-operate/",
        "user/06-reference/",
        "templates.user.03-capabilities.",
        "templates.user.04-design.",
        "templates.user.05-operate.",
        "templates.user.06-reference.",
        "01-user-facing",
        "02-developer-facing",
        "03-internal",
        "stackemic-setup",
        "stackemic-models-and-endpoints",
        "stackemic-advanced-app-architecture",
        "stackemic-dx-guardrails",
    )
    excluded = (
        ".docsdoc/changelog",
        ".docsdoc/generated-docs",
        "tools/check_docs_topology.py",
        "packages/stackemic/tests/",
    )
    active = [
        path
        for root in (
            ROOT / ".docsdoc/templates",
            ROOT / "docs/user",
            ROOT / "docs/developer",
            ROOT / "tools",
            ROOT / "packages",
        )
        for path in root.rglob("*")
        if path.is_file()
        and path.suffix in {".md", ".mdx", ".py", ".yml", ".yaml"}
        and not any(str(path.relative_to(ROOT)).startswith(prefix) for prefix in excluded)
    ]
    active.extend(path for path in (ROOT / "README.md", ROOT / "CONTRIBUTING.md") if path.is_file())
    hits = [
        f"{path}: {needle}"
        for path in active
        for needle in forbidden
        if needle in path.read_text(encoding="utf-8")
    ]
    assert hits == []


def test_template_root_content_has_no_hardcoded_relative_links() -> None:
    """Authored template root content links pages only through live references.

    A hardcoded relative ``.md`` link resolves in the local ``docs`` target
    but dangles in the Website MDX target, which renders the same pages with
    the ``.mdx`` extension; repository-file links resolve in neither Website
    page. Cross-page references must use ``<templates.* />`` live references
    and repository files must stay unlinked inline code. Skill-block content
    is excluded: it is routed to emitted ``SKILL.md`` outputs whose relative
    links are already resolved from that location by
    ``tools/check_documentation.py``.
    """

    skill_blocks = re.compile(r"<Skill\b.*?</Skill>\s*", re.DOTALL)
    fenced_code = re.compile(r"```.*?```|~~~.*?~~~", re.DOTALL)
    inline_code = re.compile(r"`[^`]*`")
    markdown_link = re.compile(r"\[[^\]]*\]\((?P<target>[^)]+)\)")
    offenders: list[str] = []
    for lane in ("user", "developer"):
        for path in sorted((ROOT / ".docsdoc/templates" / lane).rglob("*.mdx")):
            content = path.read_text(encoding="utf-8")
            root_content = inline_code.sub("", fenced_code.sub("", skill_blocks.sub("", content)))
            for match in markdown_link.finditer(root_content):
                target = match.group("target")
                if target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                line = root_content[: match.start()].count("\n") + 1
                offenders.append(
                    f".docsdoc/templates/{lane}/{path.relative_to(ROOT / '.docsdoc/templates' / lane)}:{line}:"
                    f" hardcoded root-content link target {target}"
                )
    assert offenders == []


def test_guardrail_audit_location_imports_and_applies_existing_rule(tmp_path: Path) -> None:
    audit_path = ROOT / "tools/audit_stackemic_dx.py"
    spec = importlib.util.spec_from_file_location("stackemic_dx_audit", audit_path)
    assert spec is not None and spec.loader is not None
    audit = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = audit
    spec.loader.exec_module(audit)
    fixture = tmp_path / "fixture.py"
    _write(
        fixture,
        "from stackemic import BaseModel\n\n"
        "class User(BaseModel):\n"
        "    def get(self):\n"
        "        return []\n",
    )

    findings = audit._example_python_findings(fixture)

    assert any(finding.rule == "session-import" for finding in findings)


def test_source_family_rejects_duplicate_heading(tmp_path: Path) -> None:
    checker = _checker()
    for relative in checker.SOURCE_FAMILIES["start"]:
        _write(
            tmp_path / relative,
            _source(
                "Lesson",
                headings=("Install the package", "Install the package"),
            ),
        )

    failures = checker.check_source_family(tmp_path, "start")

    assert any(
        "duplicate top-level heading: install the package" in failure for failure in failures
    )


def test_source_family_rejects_docs_ownership(tmp_path: Path) -> None:
    checker = _checker()
    for relative in checker.SOURCE_FAMILIES["composition"]:
        _write(
            tmp_path / relative,
            _source(
                "Composition",
                headings=("Use when", "Inputs", "Procedure", "Failure cases", "Next steps"),
            ).replace('  - "./packages/example"', '  - "./docs"'),
        )

    failures = checker.check_source_family(tmp_path, "composition")

    assert any(
        "implementation ownership must not include a docs directory" in failure
        for failure in failures
    )


def _skill_source(skill: str, parts: tuple[str, ...]) -> str:
    """A template that declares ``skill`` once and wraps each part in place."""

    return (
        f"---\nskills:\n  {skill}:\n    description: Test skill.\n---\n\n# {skill}\n\n"
        + "\n".join(f'<Skill skill="{skill}" part="{part}">part</Skill>' for part in parts)
        + "\n"
    )


def test_skill_sources_reject_second_declaration(tmp_path: Path) -> None:
    checker = _checker()
    owner = tmp_path / checker.SKILL_OWNER_TEMPLATES["stackemic"]
    _write(owner, _skill_source("stackemic", checker.REQUIRED_SKILL_PARTS))
    _write(
        tmp_path / ".docsdoc/templates/user/01-start/99-copy.mdx", _skill_source("stackemic", ())
    )

    failures = checker.check_skill_sources(tmp_path)

    assert any("must be declared exactly once" in failure for failure in failures)


def test_skill_sources_require_description_and_owned_parts(tmp_path: Path) -> None:
    checker = _checker()
    owner = tmp_path / checker.SKILL_OWNER_TEMPLATES["stackemic"]
    _write(
        owner,
        "---\nskills:\n  stackemic:\n    description:\n---\n\n# Overview\n\n"
        '<Skill skill="stackemic" part="overview">part</Skill>\n'
        '<Skill skill="stackemic" part="unknown">part</Skill>\n',
    )

    failures = checker.check_skill_sources(tmp_path)

    assert any("must have a non-empty description" in failure for failure in failures)
    assert any("has unknown part unknown" in failure for failure in failures)
    assert any("must have a workflow contribution" in failure for failure in failures)


def test_skill_sources_ignore_fenced_authoring_examples(tmp_path: Path) -> None:
    checker = _checker()
    owner = tmp_path / checker.SKILL_OWNER_TEMPLATES["stackemic"]
    fenced = '```mdx\n<Skill skill="stackemic" part="unknown">example</Skill>\n```\n'
    _write(
        owner,
        _skill_source("stackemic", checker.REQUIRED_SKILL_PARTS) + fenced,
    )
    for skill, relative in checker.SKILL_OWNER_TEMPLATES.items():
        if skill == "stackemic":
            continue
        _write(tmp_path / relative, _skill_source(skill, checker.REQUIRED_SKILL_PARTS))

    assert checker.check_skill_sources(tmp_path) == []


def test_skill_outputs_reject_excess_words_and_retired_ids(tmp_path: Path) -> None:
    checker = _checker()
    for adapter_root in checker.SKILL_ADAPTER_ROOTS:
        output = tmp_path / adapter_root / "stackemic" / "SKILL.md"
        _write(output, "# Stackemic\n<!-- docsdoc:managed-skill -->\n" + ("word " * 2001))
        _write(tmp_path / adapter_root / "stackemic-setup" / "SKILL.md", "# retired\n")

    failures = checker.check_skill_outputs(tmp_path)

    assert any("exceeds 2000-word budget" in failure for failure in failures)
    assert any("retired generated skill remains" in failure for failure in failures)


def test_skill_outputs_ignore_unmanaged_plugin_assets(tmp_path: Path) -> None:
    checker = _checker()
    for adapter_root in checker.SKILL_ADAPTER_ROOTS:
        for skill in checker.EXPECTED_SKILLS:
            _write(
                tmp_path / adapter_root / skill / "SKILL.md",
                f"# {skill}\n<!-- docsdoc:managed-skill -->\n",
            )
        _write(tmp_path / adapter_root / "plugin-owned" / "README.md", "plugin\n")
        _write(tmp_path / adapter_root / "plugin-skill" / "SKILL.md", "# plugin\n")

    assert checker.check_skill_outputs(tmp_path) == []


def test_guardrail_audit_location() -> None:
    audit = ROOT / "tools/audit_stackemic_dx.py"
    assert audit.is_file()


def test_generated_document_routes_require_all_adapter_roots(tmp_path: Path) -> None:
    checker = _checker()
    for adapter_root in checker.SKILL_ADAPTER_ROOTS:
        for skill in checker.EXPECTED_SKILLS:
            _write(
                tmp_path / adapter_root / skill / "SKILL.md",
                f"# {skill}\n<!-- docsdoc:managed-skill -->\n",
            )

    assert checker.check_skill_outputs(tmp_path) == []


# The MDX components that the Website renders for Stackemic pages
# (Website src/generated/mdx-component-registries/stackemic.ts), plus the Docsdoc
# blocks that Docsdoc removes before it writes a page. A page with any other
# component fails the Website build.
WEBSITE_MDX_COMPONENTS = frozenset(
    {
        "AfterContents",
        "Announcement",
        "BeforeContents",
        "Card",
        "CodeBase",
        "CodeSnippet",
        "ComparisonTable",
        "CompetencyEvidence",
        "FAQ",
        "FeatureCard",
        "FeatureGrid",
        "Hero",
        "HomeHero",
        "Mermaid",
        "NewsletterLink",
        "OptimizedImage",
        "ParallelCapabilityGraph",
        "ProductDemo",
        "ProductShowcase",
        "Profile",
        "ProfileRange",
        "Section",
        "Skill",
        "StackemicCompositionMap",
        "StackemicGraphPacket",
        "StackemicLocalRuntime",
        "StackemicPeerNetwork",
        "StackemicPixelBorderRuntime",
        "StackemicTechnologyRail",
        "StackemicThemeRuntime",
        "StackemicVectorSearch",
        "StatsGrid",
        "TabbedCode",
        "TabsBlock",
        "TechStack",
        "Theme",
        "Timeline",
        "UserStory",
        "VideoAsset",
        "VideoEmbed",
    }
)


def test_templates_use_only_components_that_the_website_renders() -> None:
    unknown: list[str] = []
    for template in sorted((ROOT / ".docsdoc/templates").rglob("*.mdx")):
        in_fence = False
        lines = template.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, 1):
            if re.match(r"\s*(```|~~~)", line):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for tag in re.findall(r"</?([A-Z][A-Za-z.]*)", re.sub(r"`[^`]*`", "", line)):
                if tag not in WEBSITE_MDX_COMPONENTS:
                    unknown.append(f"{template.relative_to(ROOT)}:{number}: <{tag}>")
    assert unknown == []
