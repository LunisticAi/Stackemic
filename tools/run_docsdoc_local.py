#!/usr/bin/env python3
"""Run native Docsdoc routes with state and effects confined to this repository.

The installed Docsdoc CLI intentionally uses a shared application service.
Repository validation instead uses Docsdoc's documented Python app boundary,
the pinned interpreter, and a private tool database and skill home. Rendering,
reference validation, and managed output changes remain owned by Docsdoc.

Isolation contract:

- Tool state (database, skill home, skill install records) lives under ``.venv-docsdoc/state`` inside
  this repository and nowhere else.
- The publishing configuration in ``.docsdoc.json`` stays authoritative.
  Its declared external docs destinations (the shared Website MDX path) are
  authorized as effect roots only so Docsdoc's project validation accepts the
  declared publishing setup. Every dispatch runs with ``output_scope="project"``,
  so Docsdoc skips any configured output outside this repository while planning
  (verified against the pinned Docsdoc: ``Generation.dispatch(output_scope=...)``
  and ``DOCSDOC_ADDITIONAL_DOCS_TARGETS_JSON``). Confinement is enforced before
  effects: a real (``--no-dry-run``) dispatch first obtains the mutation plan
  through a dry-run and ``_assert_result_confined`` fails the command if any
  planned change resolves outside the repository — nothing is written on
  failure. (Dry-run results carry the per-target change paths; materialized
  results do not, so the returned result is re-checked too, which is exact for
  dry-run commands and a cheap no-op for real ones.)
- ``--website-preview`` opts in to a representative MDX render of the user and
  developer lanes under ``build/website-preview/docs/v<docs version>`` inside this
  repository. The destination is a worktree-relative preview path and can be
  relocated with ``STACKEMIC_WEBSITE_PREVIEW_DIR``; it must always resolve
  inside this repository. It never replaces the published docs outputs and is
  never written outside the worktree.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WEBSITE_PREVIEW_DIR = "build/website-preview/docs"
WEBSITE_PREVIEW_ENV = "STACKEMIC_WEBSITE_PREVIEW_DIR"


def _state_directory() -> Path:
    state = (ROOT / ".venv-docsdoc/state").resolve()
    if not state.is_relative_to(ROOT):
        raise RuntimeError("Docsdoc tool state must remain inside the repository.")
    state.mkdir(parents=True, exist_ok=True)
    return state


def _tool_environment(overlay: Mapping[str, str] | None) -> dict[str, str]:
    """Docsdoc environment that keeps the setmyvibe skill records in tool state.

    Docsdoc asks for an approval before it runs a dispatch hook, and stores it beside its database.
    This private database has none, so the environment allows the hook of this repository.
    """

    state = _state_directory()
    records = {
        f"SETMYVIBE_{name.upper()}_DIR": str(state / f"setmyvibe-{name}")
        for name in ("config", "data", "state")
    }
    return {**records, "DOCSDOC_ALLOW_HOOKS": "true", **(overlay or {})}


def _website_preview_target(relative: str) -> dict[str, Any]:
    """Mirror the published Website docs target, redirected inside the repo.

    Like the Website target, the preview writes one folder per docs version below ``relative``.
    """

    return {
        "path": f"{relative}/v{{docs_version}}",
        "format": "mdx",
        "mdx_components": True,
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
    }


def _website_preview_environment(requested: str | None) -> dict[str, str]:
    """Build the Docsdoc env overlay that adds the in-repo website preview target."""

    raw = requested or DEFAULT_WEBSITE_PREVIEW_DIR
    preview = Path(raw)
    if not preview.is_absolute():
        preview = ROOT / preview
    preview = preview.resolve()
    if not preview.is_relative_to(ROOT):
        raise RuntimeError(
            "Website preview destination must remain inside the repository: "
            f"{preview} is outside {ROOT}."
        )
    preview.mkdir(parents=True, exist_ok=True)
    target = _website_preview_target(preview.relative_to(ROOT).as_posix())
    return {"DOCSDOC_ADDITIONAL_DOCS_TARGETS_JSON": json.dumps([target])}


def _docs_version(config: Mapping[str, Any]) -> str:
    """The docs version that Docsdoc substitutes for ``{docs_version}`` in output paths."""

    declared = config["workflow"]["docs_version"]
    text = (ROOT / declared["source"]).read_text(encoding="utf-8")
    match = re.search(declared["pattern"], text)
    if match is None:
        raise RuntimeError(f"No docs version matches {declared['pattern']!r}.")
    return str(match.group("version"))


def _main_checkout() -> Path:
    """The main checkout of this repository, also when ``ROOT`` is a linked worktree."""

    command = ["git", "-C", str(ROOT), "rev-parse", "--path-format=absolute", "--git-common-dir"]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    common = Path(result.stdout.strip())
    return common.parent if result.returncode == 0 and common.name == ".git" else ROOT


def _configured_docs_output_roots() -> tuple[str, ...]:
    """Absolute docs output destinations declared by the publishing config.

    ``.docsdoc.json`` owns the publishing configuration, including the
    shared Website MDX target; this branch must not drop it. The runner
    authorizes those declared destinations as effect roots so Docsdoc's project
    validation accepts the configuration. Isolation is enforced at runtime:
    every dispatch runs with ``output_scope="project"`` (pinned Docsdoc skips
    external targets while planning), and a real dispatch is preceded by a
    confinement-checked plan (``_assert_result_confined`` rejects any planned
    change resolving outside the repository before materialization). In-repo
    targets stay covered by the repository root and are not returned here. Like
    Docsdoc, a relative path that leaves the repository starts from the main
    checkout, so each linked worktree has the same destination.
    """

    config = json.loads((ROOT / ".docsdoc.json").read_text(encoding="utf-8"))
    roots: list[str] = []
    for target in config.get("outputs", {}).get("docs", []):
        declared = str(target.get("path", ""))
        if "{docs_version}" in declared:
            declared = declared.replace("{docs_version}", _docs_version(config))
        if not (ROOT / declared).resolve().is_relative_to(ROOT.resolve()):
            roots.append(str((_main_checkout() / declared).resolve()))
    return tuple(roots)


def _assert_result_confined(result: Mapping[str, Any]) -> None:
    """Reject any dispatch payload whose changes resolve outside the repository.

    Dry-run payloads carry the planned per-target changes, so this check is
    exact for them and — because a real dispatch is always preceded by a
    plan check in ``main`` — confines effects before any write. Materialized
    results carry no change sections, so re-checking them is a cheap no-op.
    """

    for section in ("codebase", "docs", "skills"):
        payload = result.get(section)
        if not isinstance(payload, Mapping):
            continue
        for change in payload.get("changes") or ():
            raw = str(change.get("path", ""))
            resolved = Path(raw).resolve() if raw else None
            if resolved is None or not resolved.is_relative_to(ROOT):
                raise RuntimeError(
                    "Docsdoc planned a change outside the repository: "
                    f"{raw or '<missing path>'} resolves outside {ROOT}."
                )


@contextmanager
def _application(environment: Mapping[str, str] | None = None) -> Iterator[Any]:
    import docsdoc
    from docsdoc.composition import build_app
    from docsdoc.domains import DOCSDOC_STACKS
    from stackemic import SchemaManagementConfig, Stackemic
    from stackemic.databases import SQLite
    from starlette.testclient import TestClient

    state = _state_directory()
    database = (state / "docsdoc.db").resolve()
    skill_home = (state / "skill-home").resolve()
    if not database.is_relative_to(state) or not skill_home.is_relative_to(state):
        raise RuntimeError("Docsdoc database and skill home must remain inside tool state.")
    if not database.exists():
        bootstrap = Stackemic(
            "docsdoc-local-schema",
            project_root=state,
            stacks=DOCSDOC_STACKS,
            # The revisions ship in the Docsdoc package: bootstrap records their heads.
            migrations=Path(docsdoc.__file__).parent / "schema/migrations",
            database=SQLite(str(database)),
            schema_management=SchemaManagementConfig(mode="bootstrap"),
            mode="dev",
        )
        try:
            with TestClient(bootstrap.app):
                pass
        finally:
            bootstrap.database_runtime.engine.dispose()

    app = build_app(
        database_path=str(database),
        skill_home_base=str(skill_home),
        application_root=ROOT,
        allowed_project_roots=(str(ROOT),),
        allowed_effect_roots=(str(ROOT), *_configured_docs_output_roots()),
        environment=_tool_environment(environment),
    )
    try:
        with TestClient(app.app):
            yield app
    finally:
        app.database_runtime.engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("doctor", "status", "dispatch"))
    parser.add_argument("--project-root", type=Path, default=ROOT)
    parser.add_argument("--target", choices=("all", "codebase", "docs", "skills"), default="all")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--full-details", action="store_true")
    parser.add_argument("--dry-run", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--output", choices=("json",), default="json")
    parser.add_argument(
        "--website-preview",
        nargs="?",
        const=os.environ.get(WEBSITE_PREVIEW_ENV, DEFAULT_WEBSITE_PREVIEW_DIR),
        default=None,
        metavar="DIR",
        help=(
            "Also render user/developer lanes as MDX under a worktree-relative "
            "preview directory (default: "
            f"{DEFAULT_WEBSITE_PREVIEW_DIR}, override with {WEBSITE_PREVIEW_ENV})."
        ),
    )
    args = parser.parse_args()
    if args.project_root.resolve() != ROOT:
        parser.error("--project-root must identify this repository")
    try:
        from docsdoc.domains import Generation, Quality

        environment = (
            _website_preview_environment(args.website_preview) if args.website_preview else None
        )
        with _application(environment) as app:
            if args.command == "doctor":
                result = app.stack(Quality).doctor(project=str(ROOT), strict=args.strict)
            elif args.command == "status":
                result = app.stack(Quality).status(
                    project=str(ROOT), full_details=args.full_details
                )
            else:
                if args.dry_run:
                    result = app.stack(Generation).dispatch(
                        project=str(ROOT),
                        target=args.target,
                        strict=args.strict,
                        dry_run=True,
                        output_scope="project",
                    )
                    _assert_result_confined(result)
                else:
                    # A real dispatch must not write before confinement is
                    # proven. The dry-run payload is the only one that carries
                    # the planned change paths, so check the plan first; the
                    # materialized result is re-checked afterwards (a no-op
                    # today, and a guard if Docsdoc ever starts reporting
                    # changes on real dispatches).
                    plan = app.stack(Generation).dispatch(
                        project=str(ROOT),
                        target=args.target,
                        strict=args.strict,
                        dry_run=True,
                        output_scope="project",
                    )
                    _assert_result_confined(plan)
                    if plan.get("ok") is False:
                        print(json.dumps(plan))
                        return 1
                    result = app.stack(Generation).dispatch(
                        project=str(ROOT),
                        target=args.target,
                        strict=args.strict,
                        dry_run=False,
                        output_scope="project",
                    )
                    _assert_result_confined(result)
        print(json.dumps(result))
    except Exception as exc:
        print(f"Docsdoc {args.command} failed: {exc}", file=sys.stderr)
        return 1
    return 0 if result.get("ok") is not False else 1


if __name__ == "__main__":
    raise SystemExit(main())
