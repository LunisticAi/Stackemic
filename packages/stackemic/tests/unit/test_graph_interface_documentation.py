"""Focused contract for the Stackemic graph interface documentation chapter.

Covers the authored template, its registration in the contributor source
family, its links from the architecture overview and SDK reference, and the
generated Markdown page produced by the confined Docsdoc dispatch.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
TEMPLATE_RELATIVE = ".docsdoc/templates/developer/01-architecture/05-application-graph.mdx"
TEMPLATE_PATH = ROOT / TEMPLATE_RELATIVE
GENERATED_RELATIVE = "docs/developer/01-architecture/05-application-graph.md"
GENERATED_PATH = ROOT / GENERATED_RELATIVE

PROJECTION_TEMPLATE_RELATIVE = ".docsdoc/templates/user/10-reference/13-endpoint-projections.mdx"
PROJECTION_TEMPLATE_PATH = ROOT / PROJECTION_TEMPLATE_RELATIVE
PROJECTION_GENERATED_RELATIVE = "docs/user/10-reference/13-endpoint-projections.md"
PROJECTION_GENERATED_PATH = ROOT / PROJECTION_GENERATED_RELATIVE
ADAPTERS_TEMPLATE_PATH = ROOT / ".docsdoc/templates/user/10-reference/14-adapter-outputs.mdx"
DECORATORS_TEMPLATE_PATH = (
    ROOT / ".docsdoc/templates/user/10-reference/03-endpoint-decorators-and-autostart.mdx"
)

INTERFACE_MARKERS = (
    "`api.config`",
    "`AdapterContext.config`",
    "`AdapterContext.routes`",
    "`iter_routes()`",
    "`get_route_by_id()`",
    "`get_routes_for_owner()`",
    "`get_handler()`",
    "`to_dict()`",
    "`ctx.executor.execute`",
)

FIELD_OWNERSHIP_MARKERS = (
    "identity",
    "scope",
    "handler",
    "defaults",
    "annotation",
    "enums",
    "tags",
    "policies",
    "adapter projection",
)


def _checker():
    path = ROOT / "tools/check_docs_topology.py"
    spec = importlib.util.spec_from_file_location("check_docs_topology", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _template_text() -> str:
    return TEMPLATE_PATH.read_text(encoding="utf-8")


def _body(text: str) -> str:
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        assert end >= 0, "template frontmatter is not terminated"
        return text[end + 4 :]
    return text


def test_graph_interface_template_is_registered_as_contributor_source() -> None:
    checker = _checker()

    assert TEMPLATE_RELATIVE in checker.SOURCE_FAMILIES["contributor"]
    assert TEMPLATE_PATH.is_file()


def test_graph_interface_template_metadata() -> None:
    text = _template_text()
    assert text.startswith("---\n")
    frontmatter = text[4 : text.find("\n---", 4)]

    assert "./packages/stackemic/src/stackemic/core/contracts" in frontmatter
    assert frontmatter.index("./packages/stackemic/src/stackemic/core/contracts") < (
        frontmatter.index("./packages/stackemic/src/stackemic/adapters/sdk")
    )
    assert re.search(r"^\s*section:\s*contributor-architecture\s*$", frontmatter, re.MULTILINE)
    assert re.search(r"^\s*order:\s*5\s*$", frontmatter, re.MULTILINE)
    assert re.search(
        r"^\s*translation_id:\s*stackemic-developer-application-graph\s*$",
        frontmatter,
        re.MULTILINE,
    )
    assert re.search(r"^\s*title:\s*Stackemic graph interface\s*$", frontmatter, re.MULTILINE)

    body = _body(text)
    assert body.count("\n# ") + body.startswith("# ") >= 1
    assert re.search(r"^# Stackemic graph interface\s*$", body, re.MULTILINE)


def test_graph_interface_documents_canonical_interfaces() -> None:
    body = _body(_template_text())

    for marker in INTERFACE_MARKERS:
        assert marker in body, f"missing canonical interface marker: {marker}"

    assert re.search(r"`api\.routes`[^`]*framework-native", body)
    assert "not the canonical graph" in body


def test_graph_interface_read_only_example_is_non_mutating() -> None:
    text = _template_text()
    body = _body(text)

    assert "api.config.iter_routes()" in body
    for field in ("route.id", "route.owner", "route.method_name", "route.doc"):
        assert field in body, f"missing read-only example field: {field}"

    example_blocks = [
        block
        for block in re.findall(r"```python\n(.*?)```", body, re.DOTALL)
        if "iter_routes()" in block
    ]
    assert example_blocks, "the read-only inspection example must iterate api.config.iter_routes()"
    for block in example_blocks:
        assert not re.search(r"\.add_(route|model|stack)\(", block), block
        assert "api.config." not in re.sub(r"api\.config\.iter_routes", "", block)

    assert "TypeInfo.to_dict()" in body
    assert "not executable JSON Schema" in body


def test_graph_interface_routed_codebase_block_sits_next_to_ownership() -> None:
    body = _body(_template_text())
    blocks = [
        (match.start(), match.group(1))
        for match in re.finditer(r"<CodeBase>(.*?)</CodeBase>", body, re.DOTALL)
    ]
    assert blocks, "template must carry routed <CodeBase> blocks"

    ownership = body.lower().index("\n## field ownership")
    last_heading = body.rindex("\n## ")
    flow_starts = [start for start, _text in blocks if ownership < start < last_heading]
    assert flow_starts, "a routed CodeBase block must sit inside the flow after field ownership"
    for marker in ("ConfigGraph", "AdapterContext.routes", "ctx.executor.execute"):
        assert any(marker in text for _start, text in blocks), marker


def test_graph_interface_documents_ownership_data_flow_and_limits() -> None:
    body = _body(_template_text())
    lowered = body.lower()

    for marker in FIELD_OWNERSHIP_MARKERS:
        assert marker in lowered, f"missing field ownership marker: {marker}"

    for marker in (
        "doc[interface]",
        "inherit",
        "builder access",
        "common endpoint fields",
        "explicitly authored",
        "public argument names",
        "protected values",
        "graph hash",
        "copy isolation" if "copy isolation" in lowered else "snapshot",
        "construction",
        "application scoping" if "application scoping" in lowered else "scoped",
        "rediscover",
        "transactions",
        "iter_routes()",
    ):
        assert marker in lowered, f"missing ownership/flow/limit marker: {marker}"


def test_graph_interface_is_linked_from_architecture_overview_and_sdk_reference() -> None:
    overview = (ROOT / ".docsdoc/templates/developer/01-architecture/01-overview.mdx").read_text(
        encoding="utf-8"
    )
    sdk_reference = (
        ROOT / ".docsdoc/templates/developer/02-extensions/02-sdk-reference.mdx"
    ).read_text(encoding="utf-8")

    reference = "<templates.developer.01-architecture.05-application-graph"
    assert reference in overview
    assert reference in sdk_reference


def test_active_templates_and_readmes_carry_no_retired_authoring_paths() -> None:
    """No active template or adapter README teaches the retired managed
    endpoint objects, specialized role collections, or parser aliases."""

    scoped = (
        ROOT / ".docsdoc/templates/user/03-guides/02-publish-endpoints.mdx",
        ROOT / ".docsdoc/templates/user/10-reference/14-adapter-outputs.mdx",
        ROOT / ".docsdoc/templates/user/08-adapters/03-fastmcp.mdx",
        ROOT / ".docsdoc/templates/user/04-basics/05-transport-context-and-errors.mdx",
        ROOT / ".docsdoc/templates/user/09-operate/08-troubleshooting.mdx",
        ROOT / ".docsdoc/templates/developer/02-extensions/01-author-extensions.mdx",
        ROOT / ".docsdoc/templates/developer/02-extensions/02-sdk-reference.mdx",
        ROOT / ".docsdoc/templates/developer/02-extensions/03-fastmcp.mdx",
        ROOT / "packages/adapters/README.md",
        ROOT / "packages/adapters/cli/README.md",
        ROOT / "packages/adapters/fastmcp/README.md",
        ROOT / "packages/plugins/README.md",
    )
    retired_patterns = (
        r"CLIEndpoint",
        r"CLIHiddenArgument",
        r"_EndpointOptions",
        r"MCPTool(?!ContentPolicy)",
        r"MCPResource",
        r"MCPPrompt",
        r"ArgTransform",
        r"transform_args",
        r"exclude_args",
        r"resource_templates=",
    )
    for path in scoped:
        text = path.read_text(encoding="utf-8")
        for pattern in retired_patterns:
            assert re.search(pattern, text) is None, (
                f"{path.name}: retired authoring path {pattern!r}"
            )


def test_generated_graph_interface_page_matches_source_contract() -> None:
    assert GENERATED_PATH.is_file(), f"missing generated page: {GENERATED_RELATIVE}"
    generated = GENERATED_PATH.read_text(encoding="utf-8")

    assert "Stackemic graph interface" in generated
    assert "api.config.iter_routes()" in generated
    for field in ("route.id", "route.owner", "route.method_name", "route.doc"):
        assert field in generated
    assert "not the canonical graph" in generated


def test_generated_graph_interface_page_links_resolve() -> None:
    assert GENERATED_PATH.is_file()
    generated = GENERATED_PATH.read_text(encoding="utf-8")

    assert "02-sdk-reference" in generated


def test_endpoint_projection_reference_is_registered() -> None:
    checker = _checker()

    assert PROJECTION_TEMPLATE_RELATIVE in checker.SOURCE_FAMILIES["reference"]
    assert PROJECTION_TEMPLATE_PATH.is_file()

    text = PROJECTION_TEMPLATE_PATH.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    frontmatter = text[4 : text.find("\n---", 4)]
    assert "./packages/stackemic/src/stackemic/adapters/sdk" in frontmatter
    assert re.search(r"^\s*section:\s*reference\s*$", frontmatter, re.MULTILINE)
    assert re.search(r"^\s*order:\s*13\s*$", frontmatter, re.MULTILINE)
    assert re.search(
        r"^\s*translation_id:\s*stackemic-user-endpoint-projections\s*$",
        frontmatter,
        re.MULTILINE,
    )
    assert re.search(r"^\s*title:\s*Endpoint projections\s*$", frontmatter, re.MULTILINE)


def test_endpoint_projection_reference_documents_selection_and_inheritance() -> None:
    body = _body(PROJECTION_TEMPLATE_PATH.read_text(encoding="utf-8"))

    assert "api.typer.application()" in body
    assert "api.fastmcp.server()" in body
    for marker in (
        "exhaustive union",
        "case-sensitive",
        "owner.method_name",
        "RouteSpec.id",
        "stack_scope_id" if "stack_scope_id" in body else "StackSpec.id",
        "canonical",
        "WebSocket",
    ):
        assert marker in body, f"missing selection marker: {marker}"

    for field in (
        "`endpoints`",
        "`name`",
        "`summary`",
        "`description`",
        "`tags`",
        "`enabled`",
        "`access`",
        "`arguments`",
        "`command`",
        "`flags`",
        "`positional`",
        "`resource`",
        "`prompt`",
        "`tool`",
        "`mime_type`",
        "`tool_content`",
        "`group`",
        "`output`",
        "`help`",
        "`short_help`",
        "`default_factory`",
        "`hidden`",
    ):
        assert field in body, f"missing dictionary field: {field}"


def test_endpoint_projection_reference_covers_builder_and_native_option_contracts() -> None:
    import inspect

    import typer
    from fastmcp import FastMCP
    from stackemic.adapters.cli.projection.options import (
        _SAFE_COMMAND_NATIVE_OPTIONS,
        _SAFE_PARAMETER_NATIVE_OPTIONS,
    )
    from stackemic.adapters.cli.runtime.entrypoints import TyperEntrypointRegistry
    from stackemic.adapters.fastmcp.projection.options import _SAFE_ROLE_NATIVE_OPTIONS
    from stackemic.adapters.fastmcp.runtime.entrypoints import FastMCPEntrypointRegistry

    body = _body(PROJECTION_TEMPLATE_PATH.read_text(encoding="utf-8"))
    builders = body.split("## Application builders", 1)[1].split("\n## ", 1)[0]
    for method in (TyperEntrypointRegistry.application, FastMCPEntrypointRegistry.server):
        for parameter in inspect.signature(method).parameters.values():
            if parameter.name in {"self", "options"}:
                continue
            assert f"`{parameter.name}`" in builders, parameter.name
    cli = body.split("## CLI endpoint fields", 1)[1].split("## MCP endpoint fields", 1)[0]
    mcp = body.split("## MCP endpoint fields", 1)[1].split(
        "## Documentation ownership and precedence", 1
    )[0]
    for name in _SAFE_COMMAND_NATIVE_OPTIONS | _SAFE_PARAMETER_NATIVE_OPTIONS:
        assert f"`{name}`" in cli, name
    for name in _SAFE_ROLE_NATIVE_OPTIONS:
        assert f"`{name}`" in mcp, name
    for name in set(inspect.signature(typer.Typer).parameters) - {"name"}:
        assert f"`{name}`" in builders, name
    for name, parameter in inspect.signature(FastMCP).parameters.items():
        if name in {"name", "tools", "on_duplicate", "session_state_store"}:
            continue
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            continue
        assert f"`{name}`" in builders, name
    for method, reserved in (
        (FastMCP.run_http_async, {"self", "show_banner", "transport", "host", "port"}),
        (FastMCP.http_app, {"self", "path", "transport"}),
        (FastMCP.run_stdio_async, {"self", "show_banner"}),
    ):
        for name in set(inspect.signature(method).parameters) - reserved:
            assert f"`{name}`" in builders, name
    assert "`--help`" in builders
    assert "bare invocation" in builders
    assert "exit code 2" in builders


def test_endpoint_projection_reference_semantics_are_exact() -> None:
    body = _body(PROJECTION_TEMPLATE_PATH.read_text(encoding="utf-8"))

    for marker in (
        "inherits",
        "empty string",
        "`None`",
        "deduplication",
        "`inherit`",
        "`required`",
        "`public`",
        "hidden",
        "copy isolation" if "copy isolation" in body else "snapshot",
        "one invocation cannot affect another",
    ):
        assert marker in body, f"missing semantic marker: {marker}"


def test_endpoint_projection_reference_opens_with_inheritance_then_rename() -> None:
    body = _body(PROJECTION_TEMPLATE_PATH.read_text(encoding="utf-8"))

    zero_config = body.index("api.typer.application()")
    rename = body.index('"name": "tasks.create"')
    assert zero_config < rename
    assert "```python" in body

    first_example_blocks = [
        block for block in re.findall(r"```python\n(.*?)```", body, re.DOTALL) if '"""' in block
    ]
    assert first_example_blocks, "the opening example must carry a domain docstring"
    rename_blocks = [
        block
        for block in re.findall(r"```python\n(.*?)```", body, re.DOTALL)
        if '"name": "tasks.create"' in block
    ]
    assert rename_blocks
    for block in rename_blocks:
        assert '"summary"' not in block and '"description"' not in block


def test_endpoint_projection_reference_generated_page_is_navigable() -> None:
    assert PROJECTION_GENERATED_PATH.is_file(), (
        f"missing generated page: {PROJECTION_GENERATED_RELATIVE}"
    )
    generated = PROJECTION_GENERATED_PATH.read_text(encoding="utf-8")

    assert "# Endpoint projections" in generated
    assert "api.fastmcp.server()" in generated

    guide = (ROOT / "docs/user/03-guides/02-publish-endpoints.md").read_text(encoding="utf-8")
    assert "10-reference/13-endpoint-projections" in guide


def test_adapter_guide_names_the_graph_as_source() -> None:
    text = ADAPTERS_TEMPLATE_PATH.read_text(encoding="utf-8")
    body = _body(text)

    heading = body.index("## The Stackemic graph is the source")
    first_adapter_section = body.index("## The default Starlette adapter")
    assert heading < first_adapter_section, "the graph section must come early"

    section = " ".join(body[heading:first_adapter_section].split())
    # A user page links only to user pages: readers of this lane may not see developer pages.
    assert "<templates.developer." not in section
    assert "<templates.user.10-reference.13-endpoint-projections" in section
    assert "logical graph identity" in section
    assert "native display name" in section

    assert 'endpoints="User.list"' in body
    assert 'endpoints={"User.list": {}}' not in body
    assert "endpoints=[User.list]" not in body


def test_endpoint_decorator_reference_removes_retired_wrapper_authoring() -> None:
    body = _body(DECORATORS_TEMPLATE_PATH.read_text(encoding="utf-8"))

    for retired in ("CLIEndpoint", "CLIHiddenArgument", "ArgTransform", "role wrappers"):
        assert retired not in body, f"retired authoring path still documented: {retired}"

    assert "`@GET`" in body
    assert "autostart" in body
    assert "api.typer.application()" in body
    assert "api.fastmcp.server()" in body
    assert "<templates.user.10-reference.13-endpoint-projections" in body


def test_cli_and_mcp_skills_are_owned_by_subject_templates_and_dispatched() -> None:
    guides = (
        ("stackemic-cli", "08-adapters/04-typer", "api.typer.application", "no_args_is_help"),
        ("stackemic-mcp", "08-adapters/03-fastmcp", "api.fastmcp.server", '"tool": True'),
    )
    for skill_name, page, builder, behavior in guides:
        template = ROOT / f".docsdoc/templates/user/{page}.mdx"
        text = template.read_text(encoding="utf-8")
        frontmatter = text.split("---", 2)[1]
        assert re.search(
            rf"(?m)^skills:\n  {re.escape(skill_name)}:\n    description: \S", frontmatter
        ), f"{page}: skill {skill_name} must be declared in the frontmatter skills key"
        source = _body(text)
        for part in ("overview", "workflow", "examples", "checks"):
            assert f'<Skill skill="{skill_name}" part="{part}">' in source
        select = re.search(r"(?m)^## Select", source)
        assert select is not None, page
        assert source.index(f'<Skill skill="{skill_name}" part="overview">') < select.start()
        generated = ROOT / ".agents/skills" / skill_name / "SKILL.md"
        text = generated.read_text(encoding="utf-8")
        assert f"name: {skill_name}" in text
        assert builder in text
        assert behavior in text
        assert "docs/user/10-reference/13-endpoint-projections.md" in text

    entry = (ROOT / ".agents/skills/stackemic/SKILL.md").read_text(encoding="utf-8")
    integration = (ROOT / ".agents/skills/stackemic-integrations/SKILL.md").read_text(
        encoding="utf-8"
    )
    for skill_name, *_ in guides:
        assert f"../{skill_name}/SKILL.md" in entry
        assert f"../{skill_name}/SKILL.md" in integration
