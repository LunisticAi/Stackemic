"""Metadata-aware hover builders for Stackemic language features."""

from __future__ import annotations

from .app_graph import BODY_METHODS, AppGraph, http_method, plural, short_type
from .endpoint_dictionary_keys import ENDPOINT_KEY_DOCUMENTATION
from .method_contracts import MethodContract
from .method_kinds import is_context_method, method_kind
from .reconciled_types import (
    ReconciledDocument,
    ReconciledEndpoint,
    ReconciledField,
    ReconciledModel,
)
from .source_types import (
    SourceAppCall,
    SourceBodyReference,
    SourceDecorator,
    SourceMethod,
    SourceModel,
    SourceRange,
    SourceWatchTarget,
)

_KIND_TITLES = {
    "private": "private method",
    "watch": "@watch method",
    "job": "@job method",
    "network": "@network method",
}


def _contains(source_range: SourceRange | None, line: int, character: int) -> bool:
    if source_range is None:
        return False
    if line < source_range.start_line - 1 or line > source_range.end_line - 1:
        return False
    if line == source_range.start_line - 1 and character < source_range.start_col:
        return False
    if line == source_range.end_line - 1 and character > source_range.end_col:
        return False
    return True


def _stack_memberships(document: ReconciledDocument, model_name: str) -> tuple[str, ...]:
    if document.metadata is None:
        return tuple()
    names: list[str] = []
    for name, stack in document.metadata.stacks.items():
        if model_name in stack.models:
            names.append(name)
    return tuple(sorted(names))


def _find_reconciled_endpoint(
    document: ReconciledDocument, method: SourceMethod, model_name: str
) -> ReconciledEndpoint | None:
    for endpoint in document.endpoints:
        if endpoint.source != method:
            continue
        if endpoint.model_name == model_name:
            return endpoint
    return None


def _source_route_for_endpoint(method: SourceMethod) -> str | None:
    for decorator in method.decorators:
        if decorator.name == "STREAM":
            continue
        if decorator.route:
            # The source keeps the route literal as written, quotes included.
            return decorator.route.strip("'\"")
    return None


def _source_http_for_endpoint(method: SourceMethod) -> str:
    if not method.decorators:
        return "GET"
    return next((dec.name for dec in method.decorators if dec.name != "STREAM"), "GET")


def _kind_decorator(method: SourceMethod, kind: str) -> SourceDecorator | None:
    return next((dec for dec in method.decorators if dec.name == kind), None)


def _keyword_text(decorator: SourceDecorator | None, name: str) -> str | None:
    if decorator is None:
        return None
    for key, value in decorator.kwargs:
        if key == name:
            return value
    return None


def _watched_target(target: SourceWatchTarget) -> str:
    if target.kind == "file" or target.path is None:
        return f"{target.name}={target.text}"
    shown = f"{target.path or '.'}/"
    if target.recursive is False:
        shown += " (direct files only)"
    if target.include:
        shown += f" (include: {', '.join(target.include)})"
    if target.exclude:
        shown += f" (exclude: {', '.join(target.exclude)})"
    return f"{target.name}={shown}"


def _watched_files(decorator: SourceDecorator | None) -> str:
    if decorator is None:
        return ""
    if any(target.kind == "folder" for target in decorator.watch_targets):
        return ", ".join(_watched_target(target) for target in decorator.watch_targets)
    parts = [f"default={arg}" for arg in decorator.args if arg is not None]
    parts += [f"{key}={value}" for key, value in decorator.kwargs if value is not None]
    return ", ".join(parts)


def method_kind_hover(method: SourceMethod, model: SourceModel, kind: str) -> dict:
    decorator = _kind_decorator(method, kind)
    lines = [
        f"### Stackemic {_KIND_TITLES[kind]} `{method.name}`",
        f"- Method name: `{model.name}.{method.name}`",
    ]
    if kind == "private":
        lines += [
            "- No route, adapter, CLI command, MCP tool, or client exposes it.",
            f"- Call it as `{model.name}.{method.name}(self, ...)`.",
            f"- Parameters: `{', '.join(method.args)}`",
        ]
    elif kind == "watch":
        lines += [
            "- The route watcher runs it when a watched file changes.",
            f"- Watched files: `{_watched_files(decorator)}`",
        ]
    elif kind == "job":
        queue = _keyword_text(decorator, "queue")
        schedule = _keyword_text(decorator, "schedule") or "none"
        lines += [
            "- The job queue or its schedule runs it.",
            f"- Queue: `{queue}`"
            if queue
            else '- Queue: `local` (`default` under `Network(scope="network")`)',
            "- `Network(scopes=...)` can override the queue.",
            f"- Schedule: `{schedule}`",
        ]
    else:
        name = _keyword_text(decorator, "name")
        lease = name.strip("'\"") if name else f"{model.name.lower()}.{method.name}"
        scope = _keyword_text(decorator, "scope") or "follows Network(scope=...)"
        lines += [
            "- The network task runner starts it.",
            f"- Lease: `network.{lease}`",
            f"- Scope: `{scope}`",
        ]
    return {
        "contents": {"kind": "markdown", "value": "\n".join(lines)},
        "range": {
            "start": {"line": method.range.start_line - 1, "character": method.range.start_col},
            "end": {"line": method.range.end_line - 1, "character": method.range.end_col},
        },
    }


def _range_payload(source_range: SourceRange) -> dict:
    return {
        "start": {"line": source_range.start_line - 1, "character": source_range.start_col},
        "end": {"line": source_range.end_line - 1, "character": source_range.end_col},
    }


def _markdown(lines: list[str], source_range: SourceRange) -> dict:
    return {
        "contents": {"kind": "markdown", "value": "\n".join(lines)},
        "range": _range_payload(source_range),
    }


def _policy_summary(options: dict) -> str | None:
    policies = options.get("policies") if isinstance(options, dict) else None
    if not isinstance(policies, dict) or not policies:
        return None
    parts = []
    for name, value in sorted(policies.items()):
        if isinstance(value, dict) and "enabled" in value:
            state = "on" if value.get("enabled") else "off"
            if name == "auth" and value.get("required"):
                state = "required"
            parts.append(f"{name} {state}")
        else:
            parts.append(str(name))
    return ", ".join(parts)


def endpoint_hover(
    method: SourceMethod,
    model: SourceModel,
    endpoint: ReconciledEndpoint | None,
    document: ReconciledDocument,
) -> dict:
    """`METHOD /path` with the request, response, and policies of one endpoint."""
    kind = method_kind(method)
    if kind is not None and kind != "http":
        return method_kind_hover(method, model, kind)
    route = endpoint.metadata if endpoint else None
    verb = http_method(method) or _source_http_for_endpoint(method)
    path = route.path if route else _source_route_for_endpoint(method) or method.name
    lines = [f"### `{verb} {path}`", f"`{model.name}.{method.name}` · stack `{model.name}`"]
    if route is None:
        lines.append("The app graph is not loaded: the path comes from source.")
    contract = _find_method_contract(document, method)
    defaults = dict(method.arg_defaults)
    request = []
    for parameter in contract.parameters if contract else ():
        if parameter.role == "self":
            continue
        role = "path" if parameter.role == "route" else "body" if verb in BODY_METHODS else "query"
        needed = "optional" if defaults.get(parameter.name) is not None else "required"
        kind_text = f"`{parameter.resolved_type}`" if parameter.resolved_type else "untyped"
        request.append(f"- `{parameter.name}` ({role}, {kind_text}, {needed})")
    if request:
        lines += ["", "**Request**", *request]
    response = short_type(route.type_info.get("return_type")) if route else None
    response = response or short_type(method.returns)
    lines.append("")
    lines.append(f"**Response**: `{response}`" if response else "**Response**: untyped")
    policies = _policy_summary(route.options) if route else None
    if policies:
        lines.append(f"**Policies**: {policies}")
    descriptions = route.type_info.get("parameter_descriptions") if route else None
    if isinstance(descriptions, dict) and descriptions:
        lines.append(
            "**Parameter docs**: "
            + "; ".join(f"`{name}`: {text}" for name, text in descriptions.items())
        )
    target = method.name_range or method.range
    return _markdown(lines, target)


def _find_method_contract(
    document: ReconciledDocument, method: SourceMethod
) -> MethodContract | None:
    for contract in document.method_contracts:
        if contract.source == method:
            return contract
    return None


def field_hover(model: ReconciledModel, field: ReconciledField) -> dict:
    """The column, nullability, and type of one model field."""
    source_field = field.source
    assert source_field is not None
    column = source_field.column
    parts = []
    if column is not None and column.column_type:
        parts.append(f"Column `{column.column_type}`")
    if column is not None and column.primary_key:
        parts.append("primary key")
    elif (field.metadata is not None and field.metadata.required) or (
        column is not None and column.nullable is False
    ):
        parts.append("not null")
    elif column is not None and column.nullable:
        parts.append("nullable")
    if column is not None and column.unique:
        parts.append("unique")
    field_type = short_type(field.metadata.type) if field.metadata else None
    if field_type is None and source_field.annotation:
        field_type = source_field.annotation.removeprefix("Mapped[").removesuffix("]")
    if field_type:
        parts.append(f"type `{field_type}`")
    lines = [f"### Field `{model.metadata_name}.{source_field.name}`", " · ".join(parts)]
    if column is not None and column.foreign_table:
        lines.append(f"References table `{column.foreign_table}`")
    return _markdown(lines, source_field.range)


def model_hover(model: ReconciledModel, document: ReconciledDocument) -> dict:
    """A Stack or model: table, route base, endpoints, fields, and users."""
    source = model.source
    assert source is not None
    graph = AppGraph(document)
    facts = graph.stack_facts(model)
    is_stack = facts.endpoints > 0 or source.is_stack_surface
    lines = [f"### {'Stack' if is_stack else 'Model'} `{source.name}`"]
    if facts.over:
        lines.append(f"Stack over `{facts.over}` (table `{facts.table}`)")
    location = []
    if facts.table:
        location.append(f"Table `{facts.table}`")
    if facts.base:
        location.append(f"route base `{facts.base}`")
    if location:
        lines.append(" · ".join(location))
    if document.metadata is None:
        lines.append("The app graph is not loaded: facts come from source.")
    endpoints = []
    for method in source.methods:
        verb = http_method(method)
        if verb is None:
            continue
        route = next((item.metadata for item in document.endpoints if item.source == method), None)
        path = route.path if route else _source_route_for_endpoint(method) or method.name
        arguments = ", ".join(name for name in method.args if name not in {"self", "cls"})
        endpoints.append(f"- `{verb} {path}` → `{method.name}({arguments})`")
    if endpoints:
        lines += ["", "**Endpoints**", *endpoints]
    fields = []
    for item in model.fields:
        if item.source is None:
            continue
        column = item.source.column
        flag = (
            "PK"
            if column is not None and column.primary_key
            else "required"
            if (item.metadata is not None and item.metadata.required)
            or (column is not None and column.nullable is False)
            else None
        )
        fields.append(f"`{item.source.name}` ({flag})" if flag else f"`{item.source.name}`")
    if facts.generated:
        fields.append(", ".join(f"`{name}`" for name in facts.generated) + " (generated)")
    if "id" in facts.generated and model.metadata is not None:
        id_type = next(
            (short_type(item.type) for item in model.metadata.fields if item.name == "id"), None
        )
        if id_type:
            lines.append(f"Key `id` · type `{id_type}`")
    if fields:
        lines += ["", "**Fields**: " + " · ".join(fields)]
    if facts.used_by:
        lines.append("**Used by**: " + ", ".join(f"`{name}`" for name in facts.used_by))
    return _markdown(
        lines,
        source.name_range
        or source.range
        or SourceRange(path=source.path, start_line=1, start_col=0, end_line=1, end_col=1),
    )


def app_hover(document: ReconciledDocument, app_call: SourceAppCall) -> dict:
    """The app: its Stacks with their tables and route counts."""
    metadata = document.metadata
    if metadata is None:
        return _markdown(
            ["### App", "The app graph is not loaded. See the problem on this line."],
            app_call.name_range,
        )
    lines = [
        f"### App `{metadata.application_id}`",
        f"{plural(len(metadata.stacks), 'stack')} · {plural(len(metadata.routes), 'route')}",
        "",
    ]
    names = list(app_call.stacks) or [stack.name for stack in metadata.stacks.values()]
    for name in names:
        stack = next((item for item in metadata.stacks.values() if item.name == name), None)
        primary = metadata.models.get(stack.primary) if stack else None
        routes = sum(1 for route in metadata.routes if route.stack_name == name)
        table = f"table `{primary.tablename}`" if primary and primary.tablename else "no table"
        if primary is not None and primary.name != name:
            table += f" (over `{primary.name}`)"
        lines.append(f"- `{name}`: {table}, {plural(routes, 'route')}")
    return _markdown(lines, app_call.name_range)


def magic_hover(name: str, model: SourceModel) -> str:
    return f"**{name}**\n\nStackemic model metadata for `{model.name}`."


def plugin_hover(
    name: str, source_range: str | None = None, option_names: tuple[str, ...] = ()
) -> str:
    details = [
        f"**Plugin `{name}`**",
    ]
    if source_range:
        details.append(f"- source: `{source_range}`")
    details.append(f"- options: `{', '.join(option_names) if option_names else 'none'}`")
    return "\n\n".join([details[0], "\n".join(details[1:])])


def stack_hover(name: str, metadata_models: tuple[str, ...] = ()) -> str:
    if metadata_models:
        return f"**Stack call `{name}`**\n\n- includes models: `{' | '.join(metadata_models)}`"
    return f"**Stack call `{name}`**"


_SESSION_VERBS = {
    "add": "insert into",
    "merge": "upsert into",
    "delete": "delete from",
    "query": "select from",
    "get": "select from",
}


def _call_hover_text(
    graph: AppGraph, method: SourceMethod, reference: SourceBodyReference
) -> str | None:
    """Session operations and calls to other Stacks; other calls have no hover."""
    if reference.kind != "attribute_call":
        return None
    owner, _, member = reference.name.partition(".")
    argument = reference.arguments[0] if reference.arguments else None
    if owner == "Session" and member in _SESSION_VERBS:
        target = (
            argument
            if member in {"query", "get"}
            else dict(method.local_constructors).get(argument or "")
        )
        table = graph.table_for_class(target) if target else None
        if table is None:
            return None
        return (
            f"`Session.{member}`: {_SESSION_VERBS[member]} table `{table}` in the transaction "
            f"of `{method.name}`. The endpoint commits it."
        )
    route = graph.route_for_call(owner, member) if owner not in {"self", "cls"} else None
    if route is None:
        return None
    return f"### `{route.http_method.upper()} {route.path}`\n`{owner}.{member}` on Stack `{owner}`"


def hover_for_position(document: ReconciledDocument, line: int, character: int) -> dict | None:
    for dictionary in document.source.endpoint_dictionaries:
        for key in dictionary.keys:
            if _contains(key.range, line, character):
                text = ENDPOINT_KEY_DOCUMENTATION.get(key.name)
                if text is None:
                    continue
                return {
                    "contents": {"kind": "markdown", "value": f"`{key.name}`: {text}"},
                    "range": {
                        "start": {
                            "line": key.range.start_line - 1,
                            "character": key.range.start_col,
                        },
                        "end": {"line": key.range.end_line - 1, "character": key.range.end_col},
                    },
                }
    for plugin_option in document.plugin_options:
        if _contains(plugin_option.range, line, character):
            return {
                "contents": {
                    "kind": "markdown",
                    "value": f"Plugin option `{plugin_option.option_name}` for `{plugin_option.plugin_name}`",
                },
                "range": {
                    "start": {
                        "line": plugin_option.range.start_line - 1,
                        "character": plugin_option.range.start_col,
                    },
                    "end": {
                        "line": plugin_option.range.end_line - 1,
                        "character": plugin_option.range.end_col,
                    },
                },
            }

    for app_call in document.source.app_calls:
        if _contains(app_call.name_range, line, character):
            return app_hover(document, app_call)

    graph = AppGraph(document)
    for model in document.models:
        if not model.source:
            continue
        for reconciled_field in model.fields:
            source_field = reconciled_field.source
            if source_field is not None and _contains(source_field.range, line, character):
                return field_hover(model, reconciled_field)

        for magic in model.source.magic:
            if _contains(magic.range, line, character):
                return {
                    "contents": {
                        "kind": "markdown",
                        "value": magic_hover(magic.name, model.source),
                    },
                    "range": {
                        "start": {
                            "line": magic.range.start_line - 1,
                            "character": magic.range.start_col,
                        },
                        "end": {"line": magic.range.end_line - 1, "character": magic.range.end_col},
                    },
                }

        for method in model.source.methods:
            if is_context_method(method) and _contains(method.name_range, line, character):
                return endpoint_hover(
                    method=method,
                    model=model.source,
                    endpoint=_find_reconciled_endpoint(document, method, model.metadata_name),
                    document=document,
                )
            for decorator in method.decorators:
                decorator_range = decorator.range
                if decorator_range is not None and _contains(decorator_range, line, character):
                    return {
                        "contents": {
                            "kind": "markdown",
                            "value": (
                                "`@STREAM` enables SSE on `@GET` or `@POST`, in either order. "
                                "Use `@STREAM` without parentheses. `Stream` holds response-local state."
                                if decorator.name == "STREAM"
                                else f"Stackemic decorator `{decorator.name}`"
                            ),
                        },
                        "range": {
                            "start": {
                                "line": decorator_range.start_line - 1,
                                "character": decorator_range.start_col,
                            },
                            "end": {
                                "line": decorator_range.end_line - 1,
                                "character": decorator_range.end_col,
                            },
                        },
                    }
                for option in decorator.option_ranges:
                    if _contains(option.range, line, character):
                        return {
                            "contents": {
                                "kind": "markdown",
                                "value": f"Decorator option `{option.name}` for `{decorator.name}`",
                            },
                            "range": {
                                "start": {
                                    "line": option.range.start_line - 1,
                                    "character": option.range.start_col,
                                },
                                "end": {
                                    "line": option.range.end_line - 1,
                                    "character": option.range.end_col,
                                },
                            },
                        }

            for body_ref in method.body_references:
                if not _contains(body_ref.range, line, character):
                    continue
                if body_ref.name == "Stream" or body_ref.name.startswith("Stream."):
                    text = (
                        "`Stream` holds state for one active streaming response. "
                        "Use `state`, `get`, `setdefault`, `update`, `clear`, or dictionary access. "
                        "Requires `@STREAM` with `@GET` or `@POST`."
                    )
                else:
                    text = _call_hover_text(graph, method, body_ref)
                if text is not None:
                    return {
                        "contents": {"kind": "markdown", "value": text},
                        "range": {
                            "start": {
                                "line": body_ref.range.start_line - 1,
                                "character": body_ref.range.start_col,
                            },
                            "end": {
                                "line": body_ref.range.end_line - 1,
                                "character": body_ref.range.end_col,
                            },
                        },
                    }

        if _contains(model.source.name_range, line, character):
            return model_hover(model, document)

    plugin_uses = [(name, rng) for name, _, rng in document.source.plugin_calls]
    for plugin_name, rng in (*plugin_uses, *document.source.plugin_classes):
        if _contains(rng, line, character):
            plugin = next(
                (item for item in document.plugins if item.metadata_name == plugin_name), None
            )
            option_names: tuple[str, ...] = ()
            plugin_path: str | None = None
            if plugin is not None and plugin.source is not None:
                plugin_path = str(plugin.source.path)
                option_names = tuple(
                    plugin.source.required_options
                    + plugin.source.default_options
                    + plugin.source.optional_options
                )
            return {
                "contents": {
                    "kind": "markdown",
                    "value": plugin_hover(plugin_name, plugin_path, option_names),
                },
                "range": {
                    "start": {"line": rng.start_line - 1, "character": rng.start_col},
                    "end": {"line": rng.end_line - 1, "character": rng.end_col},
                },
            }

    for stack_call in document.source.stack_calls:
        if _contains(stack_call.range, line, character):
            stack_metadata_models = tuple(
                model for model in _stack_memberships(document, stack_call.name)
            )
            return {
                "contents": {
                    "kind": "markdown",
                    "value": stack_hover(stack_call.name, metadata_models=stack_metadata_models),
                },
                "range": {
                    "start": {
                        "line": stack_call.range.start_line - 1,
                        "character": stack_call.range.start_col,
                    },
                    "end": {
                        "line": stack_call.range.end_line - 1,
                        "character": stack_call.range.end_col,
                    },
                },
            }

    return None
