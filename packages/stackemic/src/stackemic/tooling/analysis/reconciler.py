"""Reconcile live source index data with strict metadata snapshots."""

from __future__ import annotations

from .import_identity import model_id
from .metadata_types import (
    MetadataField,
    MetadataModel,
    MetadataRoute,
    MetadataSnapshot,
    MetadataStack,
)
from .method_contracts import build_method_contracts
from .reconciled_types import (
    ReconciledDocument,
    ReconciledEndpoint,
    ReconciledField,
    ReconcileDiagnostic,
    ReconciledModel,
    ReconciledPlugin,
    ReconciledStack,
)
from .routes import resolve_authored_route
from .source_types import SourceIndex, SourceMethod, SourceModel

_HTTP_METHODS = {"GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS", "TRACE"}


def _find_source_route(method: SourceMethod) -> tuple[str, str] | None:
    for decorator in method.decorators:
        http_method = decorator.name.upper()
        if http_method not in _HTTP_METHODS:
            continue
        return resolve_authored_route(method), http_method
    return None


def _metadata_model_module(key: str, model: MetadataModel) -> str | None:
    if model.module:
        return model.module
    if ":" in key:
        return key.rsplit(":", 1)[0]
    return None


def _index_metadata_models_by_module(
    snapshot: MetadataSnapshot,
) -> dict[str, tuple[str, MetadataModel]]:
    indexed: dict[str, tuple[str, MetadataModel]] = {}
    for key, metadata_model in snapshot.models.items():
        canonical_id = model_id(metadata_model.module, metadata_model.name)
        if canonical_id is not None and key == canonical_id:
            indexed[canonical_id] = (key, metadata_model)
    return indexed


def _index_metadata_routes(
    snapshot: MetadataSnapshot,
) -> dict[tuple[str, str, str, str | None], MetadataRoute]:
    """Index routes by owner, method, HTTP method, and authored route.

    Runtime config routes carry no authored route. Such a route is indexed with
    `None` when it is the only route of its owner, method, and HTTP method.
    """
    indexed: dict[tuple[str, str, str, str | None], MetadataRoute] = {}
    unauthored: dict[tuple[str, str, str], list[MetadataRoute]] = {}
    for route in snapshot.routes:
        if not route.owner_id:
            continue
        key = (route.owner_id, route.method_name, route.http_method.upper())
        if route.authored_route is None:
            unauthored.setdefault(key, []).append(route)
        else:
            indexed[(*key, route.authored_route)] = route
    for key, routes in unauthored.items():
        if len(routes) == 1:
            indexed[(*key, None)] = routes[0]
    return indexed


def _metadata_model_for_stack(snapshot: MetadataSnapshot, stack_name: str) -> MetadataStack | None:
    stack = snapshot.stacks.get(stack_name)
    if stack is not None:
        return stack
    for candidate in snapshot.stacks.values():
        if candidate.primary == stack_name:
            return candidate
    return None


def _artifact_payload_for_plugin_name(
    snapshot: MetadataSnapshot, plugin_name: str
) -> object | None:
    stack_payload = snapshot.artifacts.stacks.get(plugin_name)
    if isinstance(stack_payload, dict) and stack_payload:
        return dict(stack_payload)
    config_plugins = snapshot.config.get("plugins")
    if isinstance(config_plugins, dict):
        payload = config_plugins.get(plugin_name)
        if isinstance(payload, dict):
            return dict(payload)
    return None


def _build_model_match(
    source: SourceModel,
    metadata_model: MetadataModel,
    metadata_fields: dict[str, MetadataField],
    module: str | None,
) -> ReconciledModel:
    source_fields = {field.name: field for field in source.fields}
    ordered_names = [field.name for field in source.fields]
    ordered_names.extend(name for name in metadata_fields if name not in source_fields)
    fields = tuple(
        ReconciledField(
            metadata_key=name,
            source=source_fields.get(name),
            metadata=metadata_fields.get(name),
        )
        for name in ordered_names
    )
    return ReconciledModel(
        metadata_name=metadata_model.name,
        source=source,
        metadata=metadata_model,
        fields=fields,
        module=module,
    )


def reconcile_source_metadata(
    source: SourceIndex,
    metadata: MetadataSnapshot | None,
    *,
    source_module: str | None = None,
) -> ReconciledDocument:
    if metadata is None:
        return ReconciledDocument(
            source=source,
            metadata=None,
            models=tuple(),
            endpoints=tuple(),
            stacks=tuple(),
            plugins=tuple(),
            method_contracts=tuple(),
            plugin_options=tuple(),
            unmatched_metadata_models=tuple(),
            unmatched_metadata_routes=tuple(),
            unmatched_metadata_stacks=tuple(),
            diagnostics=(
                ReconcileDiagnostic(
                    code="STACKEMIC_METADATA_SOURCE_MISSING",
                    message="metadata snapshot is unavailable",
                ),
            ),
        )

    metadata_model_index = _index_metadata_models_by_module(metadata)
    metadata_route_index = _index_metadata_routes(metadata)

    used_models: set[str] = set()
    used_routes: set[str] = set()
    used_stacks: set[str] = set()

    reconciled_models: list[ReconciledModel] = []
    reconciled_endpoints: list[ReconciledEndpoint] = []
    reconciled_stacks: list[ReconciledStack] = []
    reconciled_plugins: list[ReconciledPlugin] = []
    diagnostics: list[ReconcileDiagnostic] = []

    for source_model in source.models:
        source_model_id = model_id(source_module, source_model.name)
        metadata_match = (
            metadata_model_index.get(source_model_id) if source_model_id is not None else None
        )

        metadata_key = metadata_match[0] if metadata_match is not None else None
        metadata_model = metadata_match[1] if metadata_match is not None else None
        metadata_name = source_model.name
        if metadata_model is None:
            diagnostics.append(
                ReconcileDiagnostic(
                    code="STACKEMIC_METADATA_RECONCILE_MISS",
                    message=f"No metadata model matched for source model '{source_model.name}'",
                    range=source_model.range,
                )
            )
            reconciled_models.append(
                ReconciledModel(
                    metadata_name=metadata_name,
                    source=source_model,
                    metadata=None,
                    fields=tuple(
                        ReconciledField(metadata_key=field.name, source=field, metadata=None)
                        for field in source_model.fields
                    ),
                    module=source_module,
                )
            )
            model_name_for_routes = source_model.name
        else:
            if metadata_key is not None:
                used_models.add(metadata_key)
            metadata_name = metadata_model.name
            reconciled_models.append(
                _build_model_match(
                    source_model,
                    metadata_model,
                    {field.name: field for field in metadata_model.fields},
                    source_module,
                )
            )
            model_name_for_routes = metadata_model.name

        for method in source_model.methods:
            source_route = _find_source_route(method)
            match: MetadataRoute | None = None

            if source_route is not None and metadata_key is not None:
                source_path, source_http_method = source_route
                match = metadata_route_index.get(
                    (metadata_key, method.name, source_http_method, source_path)
                ) or metadata_route_index.get((metadata_key, method.name, source_http_method, None))

            if match is None:
                diagnostics.append(
                    ReconcileDiagnostic(
                        code="STACKEMIC_METADATA_RECONCILE_MISS",
                        message=f"No metadata route matched for endpoint '{model_name_for_routes}.{method.name}'",
                        range=method.range,
                    )
                )
            else:
                used_routes.add(match.id)

            reconciled_endpoints.append(
                ReconciledEndpoint(
                    metadata_id=match.id if match else None,
                    method_name=method.name,
                    source=method,
                    metadata=match,
                    model_name=model_name_for_routes,
                )
            )

    for stack_call in source.stack_calls:
        matched_stack = _metadata_model_for_stack(metadata, stack_call.name)
        if matched_stack is not None:
            used_stacks.add(matched_stack.name)
        reconciled_stacks.append(
            ReconciledStack(
                metadata_name=stack_call.name,
                source=stack_call,
                metadata=matched_stack,
            )
        )

    for plugin in source.plugins:
        reconciled_plugins.append(
            ReconciledPlugin(
                metadata_name=plugin.name,
                source=plugin,
                metadata=_artifact_payload_for_plugin_name(metadata, plugin.name),
            )
        )

    owned_model_keys = {
        key
        for key, model in metadata.models.items()
        if _metadata_model_module(key, model) == source_module
    }
    unmatched_metadata_models = tuple(sorted(owned_model_keys - used_models))
    unmatched_metadata_routes = tuple(
        sorted(
            route.id
            for route in metadata.routes
            if route.id not in used_routes and route.owner_id in owned_model_keys
        )
    )
    unmatched_metadata_stacks = tuple(
        sorted(
            name
            for name, stack in metadata.stacks.items()
            if stack.primary in owned_model_keys
            if stack.primary not in used_models and name not in used_stacks
        )
    )

    document = ReconciledDocument(
        source=source,
        metadata=metadata,
        models=tuple(reconciled_models),
        endpoints=tuple(reconciled_endpoints),
        stacks=tuple(reconciled_stacks),
        plugins=tuple(reconciled_plugins),
        method_contracts=tuple(),
        plugin_options=source.plugin_options,
        unmatched_metadata_models=unmatched_metadata_models,
        unmatched_metadata_routes=unmatched_metadata_routes,
        unmatched_metadata_stacks=unmatched_metadata_stacks,
        diagnostics=tuple(diagnostics),
    )
    return ReconciledDocument(
        source=document.source,
        metadata=document.metadata,
        models=document.models,
        endpoints=document.endpoints,
        stacks=document.stacks,
        plugins=document.plugins,
        method_contracts=build_method_contracts(document),
        plugin_options=document.plugin_options,
        unmatched_metadata_models=document.unmatched_metadata_models,
        unmatched_metadata_routes=document.unmatched_metadata_routes,
        unmatched_metadata_stacks=document.unmatched_metadata_stacks,
        diagnostics=document.diagnostics,
    )


def reconcile_source_without_metadata(
    source: SourceIndex,
    *,
    source_module: str | None = None,
) -> ReconciledDocument:
    """Build source-backed contracts without claiming metadata reconciliation."""
    models = tuple(
        ReconciledModel(
            metadata_name=model.name,
            source=model,
            metadata=None,
            fields=tuple(
                ReconciledField(
                    metadata_key=field.name,
                    source=field,
                    metadata=None,
                )
                for field in model.fields
            ),
            module=source_module,
        )
        for model in source.models
    )
    endpoints = tuple(
        ReconciledEndpoint(
            metadata_id=None,
            method_name=method.name,
            source=method,
            metadata=None,
            model_name=model.name,
        )
        for model in source.models
        for method in model.methods
    )
    document = ReconciledDocument(
        source=source,
        metadata=None,
        models=models,
        endpoints=endpoints,
        stacks=tuple(
            ReconciledStack(
                metadata_name=stack.name,
                source=stack,
                metadata=None,
            )
            for stack in source.stack_calls
        ),
        plugins=tuple(
            ReconciledPlugin(
                metadata_name=plugin.name,
                source=plugin,
                metadata=None,
            )
            for plugin in source.plugins
        ),
        method_contracts=(),
        plugin_options=source.plugin_options,
    )
    return ReconciledDocument(
        source=document.source,
        metadata=None,
        models=document.models,
        endpoints=document.endpoints,
        stacks=document.stacks,
        plugins=document.plugins,
        method_contracts=build_method_contracts(document),
        plugin_options=document.plugin_options,
    )
