from __future__ import annotations

from stackemic.core.models.decorators import HTTP_DECORATOR_OPTION_NAMES

from .endpoint_dictionary_keys import (
    ENDPOINT_KEY_DOCUMENTATION,
    allowed_endpoint_keys,
    completion_dictionary_at,
)
from .metadata_types import MetadataModel, MetadataRoute
from .method_kinds import is_context_method
from .reconciled_types import ReconciledDocument, ReconciledModel
from .rules_model import MODEL_SETTINGS
from .source_types import SourceIndex, SourceMethod, SourceModel, SourceRange
from .types import CompletionItem

_DECORATORS = (
    "GET",
    "POST",
    "PATCH",
    "PUT",
    "DELETE",
    "OPTIONS",
    "TRACE",
    "STREAM",
    "watch",
    "job",
    "network",
)
_METHOD_KIND_DECORATORS = ("watch", "job", "network")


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


def _decorator_insert_text(decorator: str) -> str:
    if decorator == "STREAM":
        return "@STREAM"
    if decorator == "watch":
        return '@watch("")'
    return f"@{decorator}()"


def _collect_decorator_items() -> tuple[CompletionItem, ...]:
    return tuple(
        CompletionItem(
            label=decorator,
            kind="decorator",
            detail=(
                "Stackemic method decorator"
                if decorator in _METHOD_KIND_DECORATORS
                else "Stackemic endpoint decorator"
            ),
            insert_text=_decorator_insert_text(decorator),
            sort_text=decorator,
        )
        for decorator in _DECORATORS
    )


def _collect_magic_items() -> tuple[CompletionItem, ...]:
    return tuple(
        CompletionItem(
            label=magic,
            kind="magic_variable",
            detail="Stackemic model metadata",
            insert_text=magic,
            sort_text=magic,
        )
        for magic in MODEL_SETTINGS
    )


def _collect_field_items(model: SourceModel) -> tuple[CompletionItem, ...]:
    return tuple(
        CompletionItem(
            label=field.name,
            kind="field_parameter",
            detail="model field",
            insert_text=field.name,
            sort_text=field.name,
        )
        for field in model.fields
    )


def _collect_metadata_fields(metadata_model: MetadataModel) -> tuple[CompletionItem, ...]:
    return tuple(
        CompletionItem(
            label=field.name,
            kind="field_parameter",
            detail="metadata model field",
            insert_text=field.name,
            sort_text=field.name,
        )
        for field in metadata_model.fields
    )


def _collect_decorator_option_items() -> tuple[CompletionItem, ...]:
    return tuple(
        CompletionItem(
            label=option,
            kind="decorator_option",
            detail="Stackemic decorator option",
            insert_text=f"{option}=",
            sort_text=option,
        )
        for option in HTTP_DECORATOR_OPTION_NAMES
    )


def _collect_session_items() -> tuple[CompletionItem, ...]:
    return (
        CompletionItem(
            label="Session",
            kind="session_symbol",
            detail="stackemic.Session proxy",
            insert_text="Session",
            sort_text="Session",
        ),
    )


def _collect_policy_option_items(policies: dict[str, object]) -> tuple[CompletionItem, ...]:
    return tuple(
        CompletionItem(
            label=str(key),
            kind="policy_key",
            detail="Route policy key",
            insert_text=str(key),
            sort_text=str(key),
        )
        for key in sorted(policies.keys(), key=str)
    )


def _collect_enum_value_items(metadata_model: MetadataModel | None) -> tuple[CompletionItem, ...]:
    if metadata_model is None:
        return tuple()
    values: set[str] = set()
    for enum_values in metadata_model.enums.values():
        if isinstance(enum_values, dict):
            for key in enum_values.keys():
                values.add(repr(key))
        elif isinstance(enum_values, (list, tuple, set)):
            for value in enum_values:
                values.add(repr(value))
    return tuple(
        CompletionItem(
            label=value,
            kind="enum_value",
            detail="metadata enum value",
            insert_text=value,
            sort_text=value,
        )
        for value in sorted(values)
    )


def _collect_route_placeholders(
    document: ReconciledDocument, model_name: str | None
) -> tuple[CompletionItem, ...]:
    metadata = document.metadata
    if metadata is None:
        return tuple()
    placeholders = {
        route.path
        for route in metadata.routes
        if route.owner == (model_name or route.owner) and route.path
    }
    return tuple(
        CompletionItem(
            label=path,
            kind="route_placeholder",
            detail="metadata route path",
            insert_text=f'"{path}"',
            sort_text=path,
        )
        for path in sorted(placeholders)
    )


def _collect_client_operation_items(document: ReconciledDocument) -> tuple[CompletionItem, ...]:
    metadata = document.metadata
    if metadata is None:
        return tuple()
    client_payload = metadata.artifacts.client
    if not isinstance(client_payload, dict):
        return tuple()
    operations = client_payload.get("operations")
    if not isinstance(operations, dict):
        return tuple()

    operation_ids: set[str] = set()
    for key, value in operations.items():
        operation_ids.add(str(key))
        if isinstance(value, str):
            operation_ids.add(value)
        elif isinstance(value, dict):
            operation_id = value.get("id")
            if isinstance(operation_id, str):
                operation_ids.add(operation_id)

    return tuple(
        CompletionItem(
            label=operation_id,
            kind="client_operation",
            detail="generated client operation",
            insert_text=operation_id,
            sort_text=operation_id,
        )
        for operation_id in sorted(operation_ids)
    )


def _collect_model_stack_items(
    document: ReconciledDocument, line: int, character: int
) -> tuple[CompletionItem, ...]:
    del line, character
    stack_names = (
        tuple(document.metadata.stacks.keys()) if document.metadata is not None else tuple()
    )
    return tuple(
        CompletionItem(
            label=name,
            kind="stack_name",
            detail="metadata stack",
            insert_text=name,
            sort_text=name,
        )
        for name in sorted(stack_names)
    )


def _find_method(
    document: ReconciledDocument, line: int, character: int
) -> tuple[SourceModel | None, SourceMethod | None]:
    for model in document.source.models:
        for method in model.methods:
            if _contains(method.range, line, character):
                return model, method
            for decorator in method.decorators:
                if _contains(decorator.range, line, character):
                    return model, method
    return None, None


def _find_model(document: ReconciledDocument, line: int, character: int) -> SourceModel | None:
    for model in document.source.models:
        if _contains(model.range, line, character):
            return model
    return None


def _collect_plugin_items(
    document: ReconciledDocument,
    source: SourceIndex,
    line: int,
    character: int,
    model_name: str | None,
) -> tuple[CompletionItem, ...]:
    if model_name is None:
        return tuple()

    for plugin_name, _opts, rng in source.plugin_calls:
        if not _contains(rng, line, character):
            continue

        plugin = next((p for p in source.plugins if p.name == plugin_name), None)
        if plugin is None:
            metadata_options = _metadata_plugin_options(document, plugin_name)
            return tuple(
                CompletionItem(
                    label=option,
                    kind="plugin_option",
                    detail=f"{plugin_name} option",
                    insert_text=f"{option}=",
                    sort_text=option,
                )
                for option in metadata_options
            )

        options = tuple(
            dict.fromkeys(
                (*plugin.required_options, *plugin.default_options, *plugin.optional_options)
            )
        )
        return tuple(
            CompletionItem(
                label=option,
                kind="plugin_option",
                detail=f"{plugin_name} option",
                insert_text=f"{option}=",
                sort_text=option,
            )
            for option in options
        )
    return tuple()


def _metadata_plugin_options(document: ReconciledDocument, plugin_name: str) -> tuple[str, ...]:
    metadata = document.metadata
    if metadata is None:
        return tuple()
    payload = metadata.artifacts.client
    if isinstance(payload, dict):
        plugin_payload = payload.get("plugins")
        if isinstance(plugin_payload, dict):
            entry = plugin_payload.get(plugin_name)
            if isinstance(entry, dict):
                return _options_from_mapping(entry)

    stack_payload = metadata.artifacts.models
    if isinstance(stack_payload, dict):
        entry = stack_payload.get(plugin_name)
        if isinstance(entry, dict):
            return _options_from_mapping(entry)
    return tuple()


def _options_from_mapping(payload: dict[str, object]) -> tuple[str, ...]:
    options: set[str] = set()
    for key in ("required", "required_options", "default_options", "optional_options", "options"):
        value = payload.get(key)
        if isinstance(value, dict):
            options.update(str(k) for k in value.keys())
        elif isinstance(value, (list, tuple, set)):
            options.update(str(item) for item in value)
    return tuple(sorted(options))


def _matched_reconciled_model(
    document: ReconciledDocument, model_name: str | None
) -> ReconciledModel | None:
    if model_name is None:
        return None
    for candidate in document.models:
        if candidate.metadata_name == model_name:
            return candidate
        if candidate.source is not None and candidate.source.name == model_name:
            return candidate
    return None


def _route_for_method(
    document: ReconciledDocument, model_name: str | None, method_name: str | None
) -> MetadataRoute | None:
    if model_name is None or method_name is None:
        return None
    metadata = document.metadata
    if metadata is None:
        return None
    for route in metadata.routes:
        if route.owner == model_name and route.method_name == method_name:
            return route
    return None


def _is_endpoint(
    method: SourceMethod | None,
    model_name: str | None,
    line: int,
    character: int,
) -> bool:
    if method is None:
        return False
    if method.name in {"get", "post", "put", "patch", "delete"}:
        return True
    return any(
        _contains(dec.range, line, character)
        and dec.name.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"}
        for dec in method.decorators
    )


def _model_completion_items(
    document: ReconciledDocument, model: SourceModel
) -> tuple[CompletionItem, ...]:
    reconciled = _matched_reconciled_model(document, model.name)
    if reconciled and reconciled.metadata is not None:
        return tuple(
            (
                _collect_metadata_fields(reconciled.metadata)
                + _collect_enum_value_items(reconciled.metadata)
            )
        )
    return _collect_field_items(model)


def completion_items_for_position(
    document: ReconciledDocument,
    line: int,
    character: int,
) -> tuple[CompletionItem, ...]:
    source = document.source
    dictionary = completion_dictionary_at(source, line, character)
    if dictionary is not None:
        return tuple(
            CompletionItem(
                label=key,
                kind="endpoint_option",
                detail=ENDPOINT_KEY_DOCUMENTATION.get(key, "Endpoint option"),
                insert_text=f'"{key}"',
                sort_text=key,
            )
            for key in sorted(allowed_endpoint_keys(dictionary))
        )
    items: list[CompletionItem] = []
    items.extend(_collect_decorator_items())
    items.extend(_collect_magic_items())
    items.extend(_collect_model_stack_items(document, line, character))
    items.extend(
        CompletionItem(
            label=model.name,
            kind="model_name",
            detail="model",
            insert_text=model.name,
            sort_text=model.name,
        )
        for model in source.models
    )
    items.extend(_collect_client_operation_items(document))

    model, method = _find_method(document, line, character)
    if method is not None:
        if any(dec.name == "STREAM" for dec in method.decorators):
            items.extend(
                CompletionItem(
                    label=f"Stream.{name}",
                    kind="property",
                    detail="State scoped to this streaming response",
                    insert_text=f"Stream.{name}",
                    sort_text=f"Stream.{name}",
                )
                for name in ("state", "get", "setdefault", "update", "clear")
            )
        if any(
            decorator.name == "watch" and _contains(decorator.range, line, character)
            for decorator in method.decorators
        ):
            items.append(
                CompletionItem(
                    label="Folder",
                    kind="watch_target",
                    detail="Watch a folder below a files location",
                    insert_text='Folder("")',
                    sort_text="Folder",
                )
            )
        if is_context_method(method) and _contains(method.range, line, character):
            if model is not None:
                items.extend(_model_completion_items(document, model))
            items.extend(_collect_session_items())
        if _is_endpoint(method, model.name if model else None, line, character):
            if model is not None:
                items.extend(_model_completion_items(document, model))
            items.extend(_collect_session_items())
            for decorator in method.decorators:
                if _contains(decorator.name_range, line, character):
                    items.extend(_collect_decorator_option_items())
                    route = _route_for_method(document, model.name if model else None, method.name)
                    if route is not None:
                        policies = (
                            route.options.get("policies")
                            if isinstance(route.options, dict)
                            else None
                        )
                        if isinstance(policies, dict):
                            items.extend(_collect_policy_option_items(policies))
                for option in decorator.option_ranges:
                    if not _contains(option.range, line, character):
                        continue
                    items.extend(_collect_decorator_option_items())
                    if option.name == "policies":
                        route = _route_for_method(
                            document, model.name if model else None, method.name
                        )
                        if route is not None:
                            policies = (
                                route.options.get("policies")
                                if isinstance(route.options, dict)
                                else None
                            )
                            if isinstance(policies, dict):
                                items.extend(_collect_policy_option_items(policies))
                    if option.name == "route":
                        items.extend(
                            _collect_route_placeholders(document, model.name if model else None)
                        )
            if _contains(method.range, line, character):
                items.extend(
                    _collect_plugin_items(
                        document, source, line, character, model.name if model else None
                    )
                )
                return tuple(items)
    else:
        model = _find_model(document, line, character)
        items.extend(
            _collect_plugin_items(document, source, line, character, model.name if model else None)
        )
    return tuple(items)


def collect_completions(
    facts: ReconciledDocument,
    *,
    mode: str = "all",
    decorator: str | None = None,
    model: str | None = None,
    line: int = 0,
    character: int = 0,
) -> list[CompletionItem]:
    del decorator, model, mode
    return list(completion_items_for_position(facts, line, character))
