#!/usr/bin/env python3
"""Check Stackemic's source-owned documentation and generated skill topology.

Docsdoc owns parsing, reference resolution, rendering and artifact ownership.
This checker only enforces the repository's literal editorial topology.
Page headings are owned by each page: this checker enforces structural rules
(one H1, unique H2 titles) but never mandates generic heading names, so pages
can use headings that describe their actual subject.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]

EXPECTED_SKILLS = (
    "stackemic",
    "stackemic-composition",
    "stackemic-app-architecture",
    "stackemic-dynamic-stacks",
    "stackemic-vectors",
    "stackemic-embeddings",
    "stackemic-integrations",
    "stackemic-cli",
    "stackemic-mcp",
    "stackemic-extension-authoring",
    "stackemic-schema-lifecycle",
    "stackemic-production",
)

SKILL_PARTS = ("overview", "workflow", "checks", "examples", "body")
REQUIRED_SKILL_PARTS = ("overview", "workflow", "examples", "checks")
SKILL_ADAPTER_ROOTS = (".agents/skills",)
RETIRED_SKILLS = (
    "stackemic-setup",
    "stackemic-models-and-endpoints",
    "stackemic-advanced-app-architecture",
    "stackemic-dx-guardrails",
    "stackemic-complex-app-architecture",
)

SKILL_OWNER_TEMPLATES = {
    "stackemic": ".docsdoc/templates/developer/00-overview/02-agent-entry.mdx",
    "stackemic-composition": ".docsdoc/templates/user/05-composition/03-hybrid-stacks.mdx",
    "stackemic-app-architecture": ".docsdoc/templates/user/05-composition/09-app-architecture.mdx",
    "stackemic-dynamic-stacks": ".docsdoc/templates/user/05-composition/05-factories.mdx",
    "stackemic-vectors": ".docsdoc/templates/user/06-capabilities/04-vectors.mdx",
    "stackemic-embeddings": ".docsdoc/templates/user/06-capabilities/18-embeddings.mdx",
    "stackemic-integrations": ".docsdoc/templates/user/03-guides/02-publish-endpoints.mdx",
    "stackemic-cli": ".docsdoc/templates/user/08-adapters/04-typer.mdx",
    "stackemic-mcp": ".docsdoc/templates/user/08-adapters/03-fastmcp.mdx",
    "stackemic-extension-authoring": ".docsdoc/templates/developer/02-extensions/01-author-extensions.mdx",
    "stackemic-schema-lifecycle": ".docsdoc/templates/user/09-operate/04-migrations-and-recovery.mdx",
    "stackemic-production": ".docsdoc/templates/user/09-operate/03-production.mdx",
}

SOURCE_FAMILIES = {
    "start": (
        ".docsdoc/templates/user/00-overview/01-index.mdx",
        ".docsdoc/templates/user/01-start/01-install.mdx",
        ".docsdoc/templates/user/01-start/02-global-tools.mdx",
        ".docsdoc/templates/user/01-start/03-install-from-source-checkout.mdx",
    ),
    "tutorials": (
        ".docsdoc/templates/user/02-tutorial/01-first-app.mdx",
        ".docsdoc/templates/user/02-tutorial/02-frontend.mdx",
        ".docsdoc/templates/user/02-tutorial/03-cli.mdx",
        ".docsdoc/templates/user/02-tutorial/04-mcp.mdx",
        ".docsdoc/templates/user/02-tutorial/05-project-task-hybrid.mdx",
        ".docsdoc/templates/user/02-tutorial/06-task-comments.mdx",
        ".docsdoc/templates/user/02-tutorial/07-shared-report-service.mdx",
        ".docsdoc/templates/user/02-tutorial/08-reporting-orbit.mdx",
        ".docsdoc/templates/user/02-tutorial/09-plugins.mdx",
    ),
    "guides": (
        ".docsdoc/templates/user/03-guides/01-plugin-activation.mdx",
        ".docsdoc/templates/user/03-guides/02-publish-endpoints.mdx",
        ".docsdoc/templates/user/03-guides/03-react-query.mdx",
        ".docsdoc/templates/user/03-guides/04-browser-agents.mdx",
        ".docsdoc/templates/user/03-guides/05-client-requests.mdx",
        ".docsdoc/templates/user/03-guides/06-remote-mcp.mdx",
    ),
    "core": (
        ".docsdoc/templates/user/04-basics/00-stacks.mdx",
        ".docsdoc/templates/user/04-basics/02-javascript-client.mdx",
        ".docsdoc/templates/user/04-basics/01-models-and-fields.mdx",
        ".docsdoc/templates/user/04-basics/02-endpoints.mdx",
        ".docsdoc/templates/user/04-basics/03-session-and-database.mdx",
        ".docsdoc/templates/user/06-capabilities/06-request-policies.mdx",
        ".docsdoc/templates/user/04-basics/04-request-contracts.mdx",
        ".docsdoc/templates/user/09-operate/06-bootstrap.mdx",
        ".docsdoc/templates/user/06-capabilities/03-file-uploads.mdx",
        ".docsdoc/templates/user/06-capabilities/02-collection-endpoints.mdx",
        ".docsdoc/templates/user/04-basics/06-query-helpers.mdx",
        ".docsdoc/templates/user/06-capabilities/09-streaming-and-websockets.mdx",
        ".docsdoc/templates/user/06-capabilities/23-worker-pools.mdx",
    ),
    "composition": (
        ".docsdoc/templates/user/05-composition/02-stack-inheritance.mdx",
        ".docsdoc/templates/user/05-composition/03-hybrid-stacks.mdx",
        ".docsdoc/templates/user/05-composition/04-constellations.mdx",
        ".docsdoc/templates/user/05-composition/05-orbits.mdx",
        ".docsdoc/templates/user/05-composition/06-application-composition.mdx",
        ".docsdoc/templates/user/06-capabilities/19-git-orbit.mdx",
        ".docsdoc/templates/user/06-capabilities/20-commands-orbit.mdx",
        ".docsdoc/templates/user/06-capabilities/21-files-orbit.mdx",
        ".docsdoc/templates/user/06-capabilities/22-projects-orbit.mdx",
    ),
    "dynamic": (".docsdoc/templates/user/05-composition/05-factories.mdx",),
    "vectors": (
        ".docsdoc/templates/user/06-capabilities/04-vectors.mdx",
        ".docsdoc/templates/user/06-capabilities/18-embeddings.mdx",
    ),
    "integrations": (
        ".docsdoc/templates/user/06-capabilities/10-generated-clients.mdx",
        ".docsdoc/templates/user/06-capabilities/13-developer-tools.mdx",
        ".docsdoc/templates/user/06-capabilities/14-editor-diagnostics.mdx",
        ".docsdoc/templates/user/09-operate/09-runtime-tools.mdx",
        ".docsdoc/templates/user/06-capabilities/11-client-artifacts.mdx",
        ".docsdoc/templates/user/04-basics/05-transport-context-and-errors.mdx",
        ".docsdoc/templates/user/06-capabilities/12-python-client.mdx",
    ),
    "extension-concepts": (
        ".docsdoc/templates/user/06-capabilities/00-plugins.mdx",
        ".docsdoc/templates/user/06-capabilities/01-adapters.mdx",
    ),
    "plugins": (
        *(
            f".docsdoc/templates/user/07-plugins/{index:02d}-{slug}.mdx"
            for index, slug in (
                (1, "audit"),
                (2, "auth"),
                (3, "caching"),
                (4, "events"),
                (5, "idempotency"),
                (6, "logging"),
                (7, "middleware"),
                (8, "ratelimit"),
                (10, "soft_delete"),
                (11, "telemetry"),
                (12, "timestamps"),
                (13, "push"),
            )
        ),
    ),
    "adapters": (
        *(
            f".docsdoc/templates/user/08-adapters/{index:02d}-{slug}.mdx"
            for index, slug in enumerate(
                (
                    "starlette",
                    "fastapi",
                    "fastmcp",
                    "typer",
                    "swagger",
                    "webmcp",
                    "lancedb",
                    "iroh",
                    "sqlite-vectors",
                ),
                start=1,
            )
        ),
    ),
    "architecture": (
        ".docsdoc/templates/user/05-composition/09-app-architecture.mdx",
        ".docsdoc/templates/user/05-composition/10-runtime-ownership.mdx",
        ".docsdoc/templates/user/04-basics/07-endpoint-context.mdx",
        ".docsdoc/templates/user/06-capabilities/05-durable-jobs.mdx",
        ".docsdoc/templates/user/06-capabilities/14-route-watcher.mdx",
        ".docsdoc/templates/user/06-capabilities/15-node-network.mdx",
        ".docsdoc/templates/user/06-capabilities/16-files.mdx",
        ".docsdoc/templates/user/06-capabilities/17-network-tasks-and-leases.mdx",
    ),
    "extensions": (
        ".docsdoc/templates/developer/02-extensions/01-author-extensions.mdx",
        ".docsdoc/templates/developer/02-extensions/02-sdk-reference.mdx",
        ".docsdoc/templates/developer/02-extensions/03-fastmcp.mdx",
    ),
    "schema": (
        ".docsdoc/templates/user/09-operate/04-migrations-and-recovery.mdx",
        ".docsdoc/templates/user/09-operate/05-schema-lifecycle.mdx",
    ),
    "reference": (
        ".docsdoc/templates/user/10-reference/01-stackemic-constructor.mdx",
        ".docsdoc/templates/user/10-reference/02-model-metadata.mdx",
        ".docsdoc/templates/user/10-reference/03-endpoint-decorators-and-autostart.mdx",
        ".docsdoc/templates/user/10-reference/05-sqlite-options.mdx",
        ".docsdoc/templates/user/10-reference/06-query-helpers.mdx",
        ".docsdoc/templates/user/10-reference/07-request-coercion.mdx",
        ".docsdoc/templates/user/10-reference/08-error-mapping.mdx",
        ".docsdoc/templates/user/10-reference/09-constellation-and-orbit-tables.mdx",
        ".docsdoc/templates/user/10-reference/10-client-artifacts.mdx",
        ".docsdoc/templates/user/10-reference/11-schema-management.mdx",
        ".docsdoc/templates/user/10-reference/12-migration-revisions.mdx",
        ".docsdoc/templates/user/10-reference/13-endpoint-projections.mdx",
        ".docsdoc/templates/user/10-reference/14-adapter-outputs.mdx",
        ".docsdoc/templates/user/10-reference/15-vector-search.mdx",
        ".docsdoc/templates/user/10-reference/16-plugin-contracts.mdx",
    ),
    "production": (
        ".docsdoc/templates/user/09-operate/01-testing.mdx",
        ".docsdoc/templates/user/09-operate/02-security.mdx",
        ".docsdoc/templates/user/09-operate/03-production.mdx",
        ".docsdoc/templates/user/09-operate/07-observability.mdx",
        ".docsdoc/templates/user/09-operate/08-troubleshooting.mdx",
        ".docsdoc/templates/user/09-operate/10-node-network.mdx",
        ".docsdoc/templates/user/06-capabilities/07-rate-limiting.mdx",
        ".docsdoc/templates/user/06-capabilities/08-route-resilience.mdx",
    ),
    "contributor": (
        ".docsdoc/templates/developer/00-overview/01-index.mdx",
        ".docsdoc/templates/developer/00-overview/02-agent-entry.mdx",
        ".docsdoc/templates/developer/01-architecture/01-overview.mdx",
        ".docsdoc/templates/developer/01-architecture/02-persistence.mdx",
        ".docsdoc/templates/developer/01-architecture/03-runtime.mdx",
        ".docsdoc/templates/developer/01-architecture/04-request-pipeline.mdx",
        ".docsdoc/templates/developer/01-architecture/05-application-graph.mdx",
        ".docsdoc/templates/developer/03-operations/01-ci.mdx",
        ".docsdoc/templates/developer/03-operations/02-releasing.mdx",
        ".docsdoc/templates/developer/03-operations/03-release-recovery.mdx",
        ".docsdoc/templates/developer/03-operations/04-postmortems.mdx",
        ".docsdoc/templates/developer/03-operations/05-documentation.mdx",
        ".docsdoc/templates/developer/03-operations/07-global-tool-setup.mdx",
    ),
}

SUPPORTED_AUDIENCES = {"user_facing", "developer_facing"}
USER_CATEGORIES = {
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
SKILL_BLOCK = re.compile(
    r"<Skill\b(?P<attrs>[^>]*)>(?P<body>.*?)</Skill>",
    re.IGNORECASE | re.DOTALL,
)
SKILL_ATTR = re.compile(r"(?P<name>skill|part)\s*=\s*[\"'](?P<value>[^\"']+)[\"']")
HEADING = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<title>.+?)\s*#*\s*$")


def _errors_for_missing(paths: Iterable[str], root: Path) -> list[str]:
    return [
        f"{root / path}: missing source template" for path in paths if not (root / path).is_file()
    ]


def _strip_frontmatter(text: str) -> str:
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end >= 0:
            return text[end + 4 :]
    return text


def _root_prose(text: str) -> str:
    text = _strip_frontmatter(text)
    text = SKILL_BLOCK.sub("", text)
    lines: list[str] = []
    in_fence = False
    fence = ""
    for line in text.splitlines():
        marker = re.match(r"^\s*(```|~~~)", line)
        if marker:
            if not in_fence:
                in_fence, fence = True, marker.group(1)
            elif marker.group(1) == fence:
                in_fence, fence = False, ""
            continue
        if not in_fence:
            lines.append(line)
    return "\n".join(lines)


def _headings(text: str) -> tuple[list[str], list[str]]:
    h1: list[str] = []
    top: list[str] = []
    for line in _root_prose(text).splitlines():
        match = HEADING.match(line)
        if not match:
            continue
        title = re.sub(r"\s+", " ", match.group("title").strip()).lower()
        if len(match.group("hashes")) == 1:
            h1.append(title)
        if len(match.group("hashes")) == 2:
            top.append(title)
    return h1, top


def _frontmatter(text: str) -> str:
    if not text.startswith("---\n"):
        return ""
    end = text.find("\n---", 4)
    return text[4:end] if end >= 0 else ""


def check_source_family(root: Path, family: str) -> list[str]:
    """Check only templates assigned to one literal source family."""

    paths = SOURCE_FAMILIES.get(family)
    if paths is None:
        return [f"unknown documentation source family: {family}"]
    failures = _errors_for_missing(paths, root)
    for relative in paths:
        path = root / relative
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        frontmatter = _frontmatter(text)
        if not any(
            re.search(rf"^\s*{audience}\s*:", frontmatter, re.MULTILINE)
            for audience in SUPPORTED_AUDIENCES
        ):
            failures.append(f"{path}: missing supported audience frontmatter")
        if re.search(r"^\s*[- ]+[^\n]*\bdocs(?:/|[\"']?\s*$)", frontmatter, re.MULTILINE):
            failures.append(f"{path}: implementation ownership must not include a docs directory")
        h1, top = _headings(text)
        if len(h1) > 1:
            failures.append(f"{path}: more than one H1 in root prose")
        duplicates = sorted({title for title in top if top.count(title) > 1})
        failures.extend(f"{path}: duplicate top-level heading: {title}" for title in duplicates)
    return failures


def _skill_blocks(path: Path) -> list[tuple[str, str, str]]:
    blocks: list[tuple[str, str, str]] = []
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"```[\s\S]*?```|~~~[\s\S]*?~~~", "", text)
    text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    for match in SKILL_BLOCK.finditer(text):
        attrs = {
            item.group("name"): item.group("value")
            for item in SKILL_ATTR.finditer(match.group("attrs"))
        }
        blocks.append((attrs.get("skill", ""), attrs.get("part", "body"), match.group("body")))
    return blocks


def _declared_skills(frontmatter: str) -> dict[str, str]:
    """Return ``{skill: description}`` from a template's frontmatter ``skills`` key."""

    declared: dict[str, str] = {}
    in_skills = False
    current: str | None = None
    for line in frontmatter.splitlines():
        if re.match(r"^skills:\s*$", line):
            in_skills = True
            continue
        if in_skills and line and not line.startswith(" "):
            in_skills = False
        if not in_skills:
            continue
        name = re.match(r"^  ([a-z][a-z0-9-]*):\s*$", line)
        if name:
            current = name.group(1)
            declared[current] = ""
            continue
        description = re.match(r"^    description:\s*(.*?)\s*$", line)
        if description and current is not None:
            declared[current] = description.group(1)
    return declared


def check_skill_sources(root: Path) -> list[str]:
    """Check the current skill source format.

    Each skill is declared once, in the frontmatter ``skills`` key of its owner
    template, with a non-empty description. ``<Skill>`` blocks wrap text in place,
    so one part may repeat. They live only in the owner, use only known parts,
    and the owner carries every required part.
    """

    failures: list[str] = []
    templates = (
        sorted((root / ".docsdoc/templates").rglob("*.mdx"))
        if (root / ".docsdoc/templates").exists()
        else []
    )
    declared: dict[str, list[Path]] = {skill: [] for skill in EXPECTED_SKILLS}
    observed: dict[str, list[tuple[Path, str]]] = {skill: [] for skill in EXPECTED_SKILLS}
    for path in templates:
        for skill, description in _declared_skills(_frontmatter(path.read_text("utf-8"))).items():
            if skill in declared:
                declared[skill].append(path)
                if not description:
                    failures.append(f"{path}: skill {skill} must have a non-empty description")
            elif skill in RETIRED_SKILLS:
                failures.append(f"{path}: retired skill declaration: {skill}")
            else:
                failures.append(f"{path}: undeclared skill: {skill}")
        for skill, part, _body in _skill_blocks(path):
            if skill in observed:
                observed[skill].append((path, part))
            elif skill in RETIRED_SKILLS:
                failures.append(f"{path}: retired skill contribution: {skill}")
    for skill, relative in SKILL_OWNER_TEMPLATES.items():
        owner = root / relative
        if not owner.is_file():
            failures.append(f"{owner}: missing sole owner for {skill}")
            continue
        if declared[skill] != [owner]:
            failures.append(
                f"{owner}: {skill} must be declared exactly once, in the frontmatter skills key"
            )
        for path, part in observed[skill]:
            if path != owner:
                failures.append(f"{path}: {skill} contribution is not owned by {owner}")
            elif part not in SKILL_PARTS:
                failures.append(f"{owner}: {skill} has unknown part {part}")
        owned = {part for path, part in observed[skill] if path == owner}
        for part in REQUIRED_SKILL_PARTS:
            if part not in owned:
                failures.append(f"{owner}: {skill} must have a {part} contribution")
    return failures


def _skill_words(content: str) -> int:
    body = _strip_frontmatter(content)
    body = re.sub(r"<!--.*?-->", " ", body, flags=re.DOTALL)
    return len(body.split())


def check_skill_outputs(root: Path) -> list[str]:
    failures: list[str] = []
    expected = set(EXPECTED_SKILLS)
    for adapter_root_name in SKILL_ADAPTER_ROOTS:
        adapter_root = root / adapter_root_name
        actual = set()
        managed_extras = set()
        if adapter_root.is_dir():
            for path in adapter_root.iterdir():
                if not path.is_dir():
                    continue
                output = path / "SKILL.md"
                if not output.is_file():
                    if path.name in RETIRED_SKILLS:
                        failures.append(f"{output}: retired generated skill remains")
                    continue
                content = output.read_text(encoding="utf-8")
                if path.name in RETIRED_SKILLS:
                    failures.append(f"{output}: retired generated skill remains")
                    continue
                if "<!-- docsdoc:managed-skill -->" in content:
                    actual.add(path.name)
                    if path.name not in expected:
                        managed_extras.add(path.name)
        missing = sorted(expected - actual)
        extra = sorted(managed_extras)
        failures.extend(f"{adapter_root}: missing generated skill: {skill}" for skill in missing)
        failures.extend(f"{adapter_root}: unexpected generated skill: {skill}" for skill in extra)
        for skill in sorted(expected & actual):
            output = adapter_root / skill / "SKILL.md"
            if not output.is_file():
                failures.append(f"{output}: missing generated SKILL.md")
                continue
            words = _skill_words(output.read_text(encoding="utf-8"))
            limit = 2000 if skill == "stackemic" else 1500
            if words > limit:
                failures.append(f"{output}: {words} words exceeds {limit}-word budget")
    codex_root = root / ".codex/skills"
    for retired in (
        *RETIRED_SKILLS,
        "stackemic-composition",
        "stackemic-dynamic-stacks",
        "stackemic-models-and-endpoints",
        "stackemic-setup",
    ):
        path = codex_root / retired
        if path.is_symlink() or path.exists():
            failures.append(f"{path}: repository-local Codex compatibility path remains")
    return failures


def check_user_categories(root: Path) -> list[str]:
    """Require complete, unique user-page ownership and editorial categories."""
    failures: list[str] = []
    assigned = Counter(
        path
        for paths in SOURCE_FAMILIES.values()
        for path in paths
        if path.startswith(".docsdoc/templates/user/")
    )
    actual = {
        path.relative_to(root).as_posix()
        for path in (root / ".docsdoc/templates/user").rglob("*.mdx")
    }
    for relative in sorted(actual | assigned.keys()):
        if assigned[relative] != 1:
            failures.append(f"{relative}: must be assigned to exactly one source family")
        if relative not in actual:
            failures.append(f"{relative}: missing source template")
            continue
        category = Path(relative).parts[3]
        if category not in USER_CATEGORIES:
            failures.append(f"{relative}: unexpected user category: {category}")
            continue
        section, order = USER_CATEGORIES[category]
        text = (root / relative).read_text(encoding="utf-8")
        frontmatter = _frontmatter(text)
        audience = re.search(r"^user_facing:\s*\n((?:[ \t]+[^\n]*\n?)*)", frontmatter, re.MULTILINE)
        metadata = audience.group(1) if audience else ""
        title = re.search(r"^\s+title:\s*(.+)$", metadata, re.MULTILINE)
        page_titles = _headings(text)[0]
        if title:
            page_titles.append(title.group(1).strip("\"'"))
        if any(
            re.match(r"^(?:Choose|Choosing|Select|Selecting|Pick|Picking)\b", value, re.IGNORECASE)
            for value in page_titles
        ):
            failures.append(f"{relative}: chooser page must be replaced by subject documentation")
        for field, expected in (("section", section), ("section_order", str(order))):
            if not re.search(rf"^\s+{field}:\s*{expected}\s*$", metadata, re.MULTILINE):
                failures.append(f"{relative}: expected user_facing.{field}: {expected}")
    return failures


def check_implementation_catalogs(root: Path) -> list[str]:
    """Keep implementation catalogs exhaustive and free of generic guide pages."""
    failures: list[str] = []
    for directory, package_group in (("07-plugins", "plugins"), ("08-adapters", "adapters")):
        packages = {
            "./" + path.parent.relative_to(root).as_posix()
            for path in (root / "packages" / package_group).glob("*/pyproject.toml")
        }
        observed: dict[str, list[Path]] = {package: [] for package in packages}
        for template in sorted((root / ".docsdoc/templates/user" / directory).rglob("*.mdx")):
            frontmatter = _frontmatter(template.read_text(encoding="utf-8"))
            owner = re.search(
                r"(?m)^paths:\s*\n[ \t]*-[ \t]+[\"']?(\./packages/(?:plugins|adapters)/[^/\"'\s]+)",
                frontmatter,
            )
            if not re.search(r"(?m)^blueprint: extension-package\s*$", frontmatter) or (
                owner is None or owner.group(1) not in packages
            ):
                failures.append(
                    f"{template}: implementation-only catalog requires a blueprint-bound "
                    f"owner from packages/{package_group}"
                )
                continue
            observed[owner.group(1)].append(template)
        for package, pages in sorted(observed.items()):
            if len(pages) != 1:
                failures.append(
                    f"{package}: implementation-only catalog must have exactly one page"
                )
    return failures


def check_document_outputs(root: Path) -> list[str]:
    """Check every canonical source template has one published Markdown page."""

    failures: list[str] = []
    expected: set[Path] = set()
    templates = root / ".docsdoc/templates"
    for lane in ("user", "developer"):
        source_root = templates / lane
        if not source_root.is_dir():
            failures.append(f"{source_root}: missing canonical template lane")
            continue
        for source in source_root.rglob("*.mdx"):
            expected.add(root / "docs" / lane / source.relative_to(source_root).with_suffix(".md"))

    actual_root = root / "docs"
    actual = {path for lane in ("user", "developer") for path in (actual_root / lane).rglob("*.md")}
    for path in sorted(expected - actual):
        failures.append(f"{path}: missing generated documentation output")
    for path in sorted(actual - expected):
        failures.append(f"{path}: unexpected generated documentation output")
    for lane in ("user", "developer"):
        for path in (actual_root / lane).rglob("*.mdx") if (actual_root / lane).is_dir() else ():
            failures.append(f"{path}: active documentation output must be Markdown")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser()
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--family", choices=sorted(SOURCE_FAMILIES))
    scope.add_argument("--skills", action="store_true")
    scope.add_argument("--all", action="store_true")
    args = parser.parse_args()
    if args.family:
        failures = check_source_family(ROOT, args.family)
    elif args.skills:
        failures = check_skill_sources(ROOT) + check_skill_outputs(ROOT)
    else:
        failures = [
            failure for family in SOURCE_FAMILIES for failure in check_source_family(ROOT, family)
        ]
        failures.extend(check_skill_sources(ROOT))
        failures.extend(check_skill_outputs(ROOT))
        failures.extend(check_document_outputs(ROOT))
        failures.extend(check_user_categories(ROOT))
        failures.extend(check_implementation_catalogs(ROOT))
    if failures:
        print("\n".join(failures), file=sys.stderr)
        return 1
    print("Stackemic documentation topology is valid.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
