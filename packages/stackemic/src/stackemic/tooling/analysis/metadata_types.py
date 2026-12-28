"""Metadata snapshots consumed by metadata-backed analysis."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from .config import DEFAULT_METADATA_TIMEOUT_MS
from .routes import normalize_authored_route, resolve_application_route_path


@dataclass(frozen=True)
class MetadataDiagnostic:
    """Diagnostic emitted while constructing metadata snapshots."""

    code: str
    message: str
    severity: str = "error"
    # The file and 1-based line in the project that raised the failure.
    location: tuple[str, int] | None = None


@dataclass(frozen=True)
class MetadataField:
    """Generated model field metadata."""

    name: str
    type: str
    required: bool = True
    default: Any | None = None
    constraints: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MetadataModel:
    """Generated model metadata."""

    name: str
    tablename: str | None
    route_base: str | None
    module: str | None = None
    fields: tuple[MetadataField, ...] = ()
    enums: dict[str, Any] = field(default_factory=dict)
    indexes: tuple[str, ...] = ()
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MetadataRoute:
    """Generated route metadata."""

    id: str
    owner: str
    path: str
    http_method: str
    method_name: str
    authored_route: str | None = None
    owner_id: str | None = None
    type_info: dict[str, Any] = field(default_factory=dict)
    options: dict[str, Any] = field(default_factory=dict)
    doc: dict[str, Any] | None = None
    stack_name: str | None = None
    stack_scope_id: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MetadataStack:
    """Generated stack metadata."""

    name: str
    primary: str
    ingestions: tuple[str, ...] = ()
    models: tuple[str, ...] = ()
    constellations: tuple[str, ...] = ()
    plugins: tuple[str, ...] = ()
    surfaces: tuple[str, ...] = ()
    endpoint_ids: tuple[str, ...] = ()
    methods: dict[str, str] = field(default_factory=dict)
    policy_defaults: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MetadataArtifacts:
    """Cached runtime/analysis artifacts."""

    router: dict[str, Any] = field(default_factory=dict)
    models: dict[str, Any] = field(default_factory=dict)
    openapi: dict[str, Any] = field(default_factory=dict)
    stacks: dict[str, Any] = field(default_factory=dict)
    runtime_topology: dict[str, Any] = field(default_factory=dict)
    client: dict[str, Any] = field(default_factory=dict)
    devtools_view: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MetadataSource:
    """Runtime source configuration for metadata loading."""

    module: str | None = None
    symbol: str = "app"
    import_paths: tuple[str, ...] = ()
    timeout_ms: int = DEFAULT_METADATA_TIMEOUT_MS
    artifacts_path: Path | None = None


@dataclass(frozen=True)
class MetadataSnapshot:
    """Canonical snapshot used by analyzer and LSP features."""

    config: dict[str, Any]
    models: dict[str, MetadataModel]
    routes: tuple[MetadataRoute, ...]
    stacks: dict[str, MetadataStack]
    source: MetadataSource
    artifacts: MetadataArtifacts
    base_url: str = ""
    diagnostics: tuple[MetadataDiagnostic, ...] = ()
    application_id: str | None = None
    application_root: Path | None = None


def _coerce_mapping(value: Any, *, code: str, message: str) -> tuple[dict[str, Any], bool]:
    if isinstance(value, Mapping):
        return dict(value), True
    return {code: message}, False


def _coerce_list(value: Any, *, code: str, message: str) -> tuple[list[Any], bool]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return list(value), True
    return [], False


def metadata_snapshot_from_config(
    config: dict[str, object] | str,
    *,
    project_root: Path,
    source: MetadataSource,
    artifacts: MetadataArtifacts,
    application_id: str | None = None,
    application_root: Path | None = None,
) -> MetadataSnapshot:
    """
    Convert runtime-provided config payload into strict metadata DTOs.

    Legacy stringified config payloads are rejected as invalid metadata input.
    """
    diagnostics: list[MetadataDiagnostic] = []
    if isinstance(config, str):
        diagnostics.append(
            MetadataDiagnostic(
                code="STACKEMIC_METADATA_CONFIG_INVALID",
                message="metadata config must be a mapping, not a stringified payload",
            )
        )
        return MetadataSnapshot(
            config={},
            models={},
            routes=(),
            stacks={},
            source=source,
            artifacts=artifacts,
            diagnostics=tuple(diagnostics),
            application_id=application_id,
            application_root=application_root or project_root.resolve(),
        )

    cfg = dict(config)

    models_input = cfg.get("models")
    routes_input = cfg.get("routes")
    stacks_input = cfg.get("stacks")

    model_map, models_ok = _coerce_mapping(
        models_input,
        code="STACKEMIC_METADATA_CONFIG_INVALID",
        message="metadata config key 'models' must be a mapping",
    )
    if not models_ok:
        diagnostics.append(
            MetadataDiagnostic(
                code="STACKEMIC_METADATA_CONFIG_INVALID",
                message="metadata config key 'models' must be a mapping",
            )
        )

    route_list, routes_ok = _coerce_list(
        routes_input,
        code="STACKEMIC_METADATA_CONFIG_INVALID",
        message="metadata config key 'routes' must be a list",
    )
    if not routes_ok:
        diagnostics.append(
            MetadataDiagnostic(
                code="STACKEMIC_METADATA_CONFIG_INVALID",
                message="metadata config key 'routes' must be a list",
            )
        )

    stack_map, stacks_ok = _coerce_mapping(
        stacks_input,
        code="STACKEMIC_METADATA_CONFIG_INVALID",
        message="metadata config key 'stacks' must be a mapping",
    )
    if not stacks_ok:
        diagnostics.append(
            MetadataDiagnostic(
                code="STACKEMIC_METADATA_CONFIG_INVALID",
                message="metadata config key 'stacks' must be a mapping",
            )
        )

    models: dict[str, MetadataModel] = {}
    # Runtime config keys models as `<stack scope>:<qualified name>`; the analyzer
    # identity is `<module>:<name>`. Routes name their owner by the runtime key.
    runtime_model_ids: dict[str, str] = {}
    if models_ok:
        for model_name, model_payload in model_map.items():
            if not isinstance(model_payload, Mapping):
                diagnostics.append(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_CONFIG_INVALID",
                        message=f"metadata model '{model_name}' must be a mapping",
                    )
                )
                continue
            payload = dict(model_payload)
            model_name_value = payload.get("name")
            module_value = payload.get("module")
            runtime_scoped = module_value is None and isinstance(payload.get("stack_scope_id"), str)
            if runtime_scoped and isinstance(model_name_value, str):
                module_value = _module_from_qualified_name(
                    payload.get("qualified_name"), model_name_value
                )
            if not isinstance(model_name_value, str) or not isinstance(module_value, str):
                diagnostics.append(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_CONFIG_INVALID",
                        message=(f"metadata model '{model_name}' must declare module and name"),
                    )
                )
                continue
            canonical_model_id = f"{module_value}:{model_name_value}"
            if runtime_scoped:
                runtime_model_ids[str(model_name)] = canonical_model_id
                if canonical_model_id in models:
                    # One model class shared by several stack scopes.
                    continue
            elif str(model_name) != canonical_model_id:
                diagnostics.append(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_CONFIG_INVALID",
                        message=(f"metadata model identity contradicts key '{model_name}'"),
                    )
                )
                continue
            fields_raw = payload.get("fields", [])
            normalized_fields: list[MetadataField] = []
            if isinstance(fields_raw, Sequence) and not isinstance(
                fields_raw, (str, bytes, bytearray)
            ):
                for field_value in fields_raw:
                    if not isinstance(field_value, Mapping):
                        continue
                    field_payload = dict(field_value)
                    normalized_fields.append(
                        MetadataField(
                            name=str(field_payload.get("name", "")),
                            type=str(field_payload.get("type", "")),
                            required=bool(field_payload.get("required", True)),
                            default=field_payload.get("default"),
                            constraints=(
                                dict(field_payload.get("constraints", {}))
                                if isinstance(field_payload.get("constraints", {}), Mapping)
                                else {}
                            ),
                            raw=dict(field_payload),
                        )
                    )
            models[canonical_model_id] = MetadataModel(
                name=model_name_value,
                module=module_value,
                tablename=str(payload.get("tablename", "")),
                route_base=str(payload.get("route_base", "")),
                fields=tuple(normalized_fields),
                enums=(
                    dict(payload.get("enums", {}))
                    if isinstance(payload.get("enums", {}), Mapping)
                    else {}
                ),
                indexes=tuple(
                    str(index) for index in payload.get("indexes", ()) if isinstance(index, str)
                ),
                raw=dict(payload),
            )

    if models_ok and routes_ok and stacks_ok:
        _add_runtime_stack_owners(route_list, stack_map, models, runtime_model_ids)

    model_ids_by_name: dict[str, list[str]] = {}
    for model_key, metadata_model in models.items():
        model_ids_by_name.setdefault(metadata_model.name, []).append(model_key)

    routes: list[MetadataRoute] = []
    if routes_ok:
        for route_payload in route_list:
            if not isinstance(route_payload, Mapping):
                diagnostics.append(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_CONFIG_INVALID",
                        message="each route must be a mapping",
                    )
                )
                continue
            payload = dict(route_payload)
            owner = str(payload.get("owner", ""))
            owner_id_value = payload.get("owner_id")
            owner_model_id = payload.get("owner_model_id")
            if not isinstance(owner_id_value, str) and isinstance(owner_model_id, str):
                owner_id_value = runtime_model_ids.get(owner_model_id)
            if not isinstance(owner_id_value, str):
                matches = model_ids_by_name.get(owner, [])
                owner_id_value = matches[0] if len(matches) == 1 else None
            if not isinstance(owner_id_value, str) or owner_id_value not in models:
                diagnostics.append(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_CONFIG_INVALID",
                        message=(
                            "metadata route owner must resolve to one "
                            f"canonical model: {payload.get('id', '')}"
                        ),
                    )
                )
                continue
            routes.append(
                MetadataRoute(
                    id=str(payload.get("id", "")),
                    owner=owner,
                    owner_id=owner_id_value,
                    path=str(payload.get("path", "")),
                    http_method=str(payload.get("http_method", "")),
                    method_name=str(payload.get("method_name", "")),
                    authored_route=_config_authored_route(
                        models[owner_id_value],
                        str(payload.get("method_name", "")),
                    ),
                    type_info=(
                        dict(payload.get("type_info", {}))
                        if isinstance(payload.get("type_info", {}), Mapping)
                        else {}
                    ),
                    options=(
                        dict(payload.get("options", {}))
                        if isinstance(payload.get("options", {}), Mapping)
                        else {}
                    ),
                    doc=(
                        dict(payload.get("doc", {}))
                        if isinstance(payload.get("doc", {}), Mapping)
                        else None
                    ),
                    stack_name=payload.get("stack_name"),
                    stack_scope_id=payload.get("stack_scope_id"),
                    raw=dict(payload),
                )
            )

    stacks: dict[str, MetadataStack] = {}
    if stacks_ok:
        for stack_name, stack_payload in stack_map.items():
            if not isinstance(stack_payload, Mapping):
                diagnostics.append(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_CONFIG_INVALID",
                        message=f"metadata stack '{stack_name}' must be a mapping",
                    )
                )
                continue
            payload = dict(stack_payload)
            primary_raw = payload.get("primary")
            primary = (
                primary_raw
                if isinstance(primary_raw, str) and primary_raw in models
                else (
                    model_ids_by_name.get(str(primary_raw), [None])[0]
                    if len(model_ids_by_name.get(str(primary_raw), [])) == 1
                    else None
                )
            )
            if not isinstance(primary, str):
                diagnostics.append(
                    MetadataDiagnostic(
                        code="STACKEMIC_METADATA_CONFIG_INVALID",
                        message=(
                            f"metadata stack '{stack_name}' must declare a canonical primary model"
                        ),
                    )
                )
                continue
            stacks[str(stack_name)] = MetadataStack(
                name=str(payload.get("name", stack_name)),
                primary=primary,
                ingestions=tuple(
                    str(item) for item in payload.get("ingestions", []) if isinstance(item, str)
                ),
                models=tuple(
                    str(item) for item in payload.get("models", []) if isinstance(item, str)
                ),
                constellations=tuple(
                    str(item) for item in payload.get("constellations", []) if isinstance(item, str)
                ),
                plugins=tuple(
                    str(item) for item in payload.get("plugins", []) if isinstance(item, str)
                ),
                surfaces=tuple(
                    str(item) for item in payload.get("surfaces", []) if isinstance(item, str)
                ),
                policy_defaults=(
                    dict(payload.get("policy_defaults", {}))
                    if isinstance(payload.get("policy_defaults", {}), Mapping)
                    else {}
                ),
                raw=dict(payload),
            )

    return MetadataSnapshot(
        config=cfg,
        models=models,
        routes=tuple(routes),
        stacks=stacks,
        source=source,
        artifacts=artifacts,
        diagnostics=tuple(diagnostics),
        application_id=application_id,
        application_root=application_root or project_root.resolve(),
    )


def _add_runtime_stack_owners(
    route_list: list[Any],
    stack_map: dict[str, Any],
    models: dict[str, MetadataModel],
    runtime_model_ids: dict[str, str],
) -> None:
    """Register Stack classes that own routes over another model.

    In `class Tags(Stack(Tag))` the routes name `Tags` as owner, while the runtime
    config lists only the `Tag` model. The owner gets the table and route base of
    the Stack's primary model and declares no fields of its own.
    """
    for route_payload in route_list:
        if not isinstance(route_payload, Mapping):
            continue
        owner_key = route_payload.get("owner_model_id")
        owner_name = route_payload.get("owner")
        if not isinstance(owner_key, str) or owner_key in runtime_model_ids:
            continue
        if not isinstance(owner_name, str):
            continue
        scope, separator, qualified_name = owner_key.partition(":")
        module = _module_from_qualified_name(qualified_name, owner_name)
        stack_payload = stack_map.get(f"{scope}:{owner_name}")
        if not separator or module is None or not isinstance(stack_payload, Mapping):
            continue
        primary_name = stack_payload.get("primary")
        primary_ids = [
            model_id
            for runtime_key, model_id in runtime_model_ids.items()
            if runtime_key.startswith(f"{scope}:") and models[model_id].name == primary_name
        ]
        if len(primary_ids) != 1:
            continue
        primary = models[primary_ids[0]]
        owner_id = f"{module}:{owner_name}"
        runtime_model_ids[owner_key] = owner_id
        if owner_id in models:
            continue
        models[owner_id] = MetadataModel(
            name=owner_name,
            module=module,
            tablename=primary.tablename,
            route_base=primary.route_base,
            raw={"stack_scope_id": scope, "primary_model": primary_ids[0]},
        )


def _module_from_qualified_name(qualified_name: object, name: str) -> str | None:
    if not isinstance(qualified_name, str):
        return None
    module, dot, class_name = qualified_name.rpartition(".")
    return module if dot and module and class_name == name else None


def _strict_string_list(value: Any, *, label: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(
        isinstance(item, str) and item.strip() for item in value
    ):
        raise ValueError(f"{label} must be a list of non-empty strings")
    return tuple(item.strip() for item in value)


def _strict_fields(value: Any, *, model_id: str) -> tuple[MetadataField, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ValueError(f"artifact model fields must be a list: {model_id}")
    fields: list[MetadataField] = []
    for raw_field in value:
        if not isinstance(raw_field, Mapping):
            raise ValueError(f"artifact model field must be a mapping: {model_id}")
        payload = dict(raw_field)
        name = payload.get("name")
        field_type = payload.get("type")
        if not isinstance(name, str) or not name:
            raise ValueError(f"artifact model field missing name: {model_id}")
        if not isinstance(field_type, str) or not field_type:
            raise ValueError(f"artifact model field missing type: {model_id}.{name}")
        constraints = payload.get("constraints", {})
        fields.append(
            MetadataField(
                name=name,
                type=field_type,
                required=bool(payload.get("required", True)),
                default=payload.get("default"),
                constraints=(dict(constraints) if isinstance(constraints, Mapping) else {}),
                raw=payload,
            )
        )
    return tuple(fields)


def _authored_route_from_model(
    model: MetadataModel,
    method_name: str,
) -> str | None:
    for collection_name in ("routes", "http_methods"):
        collection = model.raw.get(collection_name)
        if not isinstance(collection, Mapping):
            continue
        method_payload = collection.get(method_name)
        if not isinstance(method_payload, Mapping) or "route" not in method_payload:
            continue
        return normalize_authored_route(method_payload.get("route"), method_name)
    return None


def _config_authored_route(
    model: MetadataModel,
    method_name: str,
) -> str | None:
    return _authored_route_from_model(model, method_name)


def _artifact_authored_route(
    model: MetadataModel,
    method_name: str,
) -> str:
    authored_route = _authored_route_from_model(model, method_name)
    if authored_route is None:
        model_id = f"{model.module}:{model.name}"
        raise ValueError(f"artifact model route missing authored route: {model_id}.{method_name}")
    return authored_route


def metadata_snapshot_from_artifact_v3(
    payload: Mapping[str, Any],
    *,
    source: MetadataSource,
) -> MetadataSnapshot:
    """Project strict V3 artifacts directly into analyzer metadata DTOs."""
    if payload.get("version") != 3:
        raise ValueError("artifact version must be 3")

    application = payload.get("application")
    if not isinstance(application, Mapping):
        raise ValueError("artifact is missing application identity")
    application_id = application.get("id")
    application_root_raw = application.get("root")
    if (
        not isinstance(application_id, str)
        or not application_id.strip()
        or not isinstance(application_root_raw, str)
        or not application_root_raw.strip()
    ):
        raise ValueError("artifact application identity is invalid")
    application_root = Path(application_root_raw).expanduser().resolve()
    base_url = payload.get("base_url")
    if not isinstance(base_url, str):
        raise ValueError("artifact base_url is invalid")

    models_raw = payload.get("models")
    endpoints_raw = payload.get("endpoints")
    stacks_raw = payload.get("stacks")
    if not isinstance(models_raw, Mapping):
        raise ValueError("artifact models must be a mapping")
    if not isinstance(endpoints_raw, Mapping):
        raise ValueError("artifact endpoints must be a mapping")
    if not isinstance(stacks_raw, Mapping):
        raise ValueError("artifact stacks must be a mapping")

    models: dict[str, MetadataModel] = {}
    for raw_model_id, raw_model in models_raw.items():
        model_key = str(raw_model_id)
        if not isinstance(raw_model, Mapping):
            raise ValueError(f"artifact model must be a mapping: {model_key}")
        model_payload = dict(raw_model)
        module = model_payload.get("module")
        name = model_payload.get("name")
        if not isinstance(module, str) or not isinstance(name, str):
            raise ValueError(f"artifact model identity is incomplete: {model_key}")
        canonical_id = f"{module}:{name}"
        if model_key != canonical_id:
            raise ValueError(f"artifact model identity contradicts key: {model_key}")
        table_name_raw = model_payload.get("table_name")
        if table_name_raw is None:
            table_name = None
        elif isinstance(table_name_raw, str) and table_name_raw.strip():
            table_name = table_name_raw.strip()
        else:
            raise ValueError(f"artifact model has invalid table_name: {model_key}")
        route_base_raw = model_payload.get("route_base")
        if route_base_raw is None:
            route_base = table_name
        elif isinstance(route_base_raw, str) and route_base_raw.strip():
            route_base = route_base_raw.strip()
        else:
            raise ValueError(f"artifact model has invalid route_base: {model_key}")
        enums = model_payload.get("enums", {})
        indexes_raw = model_payload.get("indexes", [])
        if not isinstance(indexes_raw, list):
            raise ValueError(f"artifact model indexes must be a list: {model_key}")
        indexes = tuple(
            str(index.get("name") or "") if isinstance(index, Mapping) else str(index)
            for index in indexes_raw
            if (isinstance(index, str) and index)
            or (
                isinstance(index, Mapping)
                and isinstance(index.get("name"), str)
                and index.get("name")
            )
        )
        models[model_key] = MetadataModel(
            name=name,
            module=module,
            tablename=table_name,
            route_base=route_base,
            fields=_strict_fields(
                model_payload.get("fields", []),
                model_id=model_key,
            ),
            enums=dict(enums) if isinstance(enums, Mapping) else {},
            indexes=indexes,
            raw=model_payload,
        )

    endpoint_payloads: dict[str, dict[str, Any]] = {}
    for raw_endpoint_id, raw_endpoint in endpoints_raw.items():
        endpoint_id = str(raw_endpoint_id)
        if not isinstance(raw_endpoint, Mapping):
            raise ValueError(f"artifact endpoint must be a mapping: {endpoint_id}")
        endpoint_payload = dict(raw_endpoint)
        if endpoint_payload.get("id") != endpoint_id:
            raise ValueError(f"artifact endpoint identity contradicts key: {endpoint_id}")
        endpoint_payloads[endpoint_id] = endpoint_payload

    stacks: dict[str, MetadataStack] = {}
    ownership: dict[str, set[tuple[str, str]]] = {}
    for raw_stack_id, raw_stack in stacks_raw.items():
        stack_id = str(raw_stack_id)
        if not isinstance(raw_stack, Mapping):
            raise ValueError(f"artifact stack must be a mapping: {stack_id}")
        stack_payload = dict(raw_stack)
        primary_model_id = stack_payload.get("primary_model_id")
        if not isinstance(primary_model_id, str) or primary_model_id not in models:
            raise ValueError(f"artifact stack has invalid primary model: {stack_id}")
        model_ids = _strict_string_list(
            stack_payload.get("model_ids"),
            label=f"artifact stack model_ids: {stack_id}",
        )
        if primary_model_id not in model_ids or any(
            model_id not in models for model_id in model_ids
        ):
            raise ValueError(f"artifact stack model ownership is invalid: {stack_id}")
        constellation_ids = _strict_string_list(
            stack_payload.get("constellation_ids"),
            label=f"artifact stack constellation_ids: {stack_id}",
        )
        surface_ids = _strict_string_list(
            stack_payload.get("surface_ids"),
            label=f"artifact stack surface_ids: {stack_id}",
        )
        endpoint_ids = _strict_string_list(
            stack_payload.get("endpoint_ids"),
            label=f"artifact stack endpoint_ids: {stack_id}",
        )
        methods_raw = stack_payload.get("methods")
        if not isinstance(methods_raw, Mapping):
            raise ValueError(f"artifact stack methods must be a mapping: {stack_id}")
        methods: dict[str, str] = {}
        for raw_method_name, raw_method in methods_raw.items():
            method_name = str(raw_method_name)
            if not method_name or not isinstance(raw_method, Mapping):
                raise ValueError(f"artifact stack method is invalid: {stack_id}.{method_name}")
            referenced_endpoint_id = raw_method.get("endpoint_id")
            if (
                not isinstance(referenced_endpoint_id, str)
                or referenced_endpoint_id not in endpoint_payloads
            ):
                raise ValueError(
                    f"artifact stack method references unknown endpoint: {stack_id}.{method_name}"
                )
            methods[method_name] = referenced_endpoint_id
            ownership.setdefault(referenced_endpoint_id, set()).add((stack_id, method_name))
        if set(endpoint_ids) != set(methods.values()):
            raise ValueError(f"artifact stack endpoint ownership is contradictory: {stack_id}")
        stacks[stack_id] = MetadataStack(
            name=stack_id,
            primary=primary_model_id,
            models=model_ids,
            constellations=constellation_ids,
            surfaces=surface_ids,
            endpoint_ids=endpoint_ids,
            methods=methods,
            raw=stack_payload,
        )

    exports_raw = payload.get("exports")
    if not isinstance(exports_raw, Mapping):
        raise ValueError("artifact exports must be a mapping")
    exported_stack_ids: set[str] = set()
    for raw_alias, raw_stack_id in exports_raw.items():
        alias = str(raw_alias)
        if not alias or not isinstance(raw_stack_id, str) or raw_stack_id not in stacks:
            raise ValueError(f"artifact export is invalid: {alias}")
        stack_payload = stacks[raw_stack_id].raw
        if stack_payload.get("export_name") != alias:
            raise ValueError(f"artifact export contradicts stack identity: {alias}")
        exported_stack_ids.add(raw_stack_id)
    if exported_stack_ids != set(stacks):
        raise ValueError("artifact stacks and exports are contradictory")

    routes: list[MetadataRoute] = []
    for endpoint_id, endpoint_payload in endpoint_payloads.items():
        actual_owners = ownership.get(endpoint_id, set())
        if not actual_owners:
            raise ValueError(f"artifact endpoint has no stack ownership: {endpoint_id}")
        related_raw = endpoint_payload.get("related_methods")
        if not isinstance(related_raw, list):
            raise ValueError(f"artifact endpoint missing related_methods: {endpoint_id}")
        declared_owners: set[tuple[str, str]] = set()
        related_by_owner: dict[tuple[str, str], dict[str, Any]] = {}
        for raw_related in related_raw:
            if not isinstance(raw_related, Mapping):
                raise ValueError(f"artifact endpoint related method is invalid: {endpoint_id}")
            related = dict(raw_related)
            owner_id = related.get("model_id")
            related_method_name = related.get("method_name")
            if not isinstance(owner_id, str) or not isinstance(related_method_name, str):
                raise ValueError(f"artifact endpoint related method lacks ownership: {endpoint_id}")
            key = (owner_id, related_method_name)
            declared_owners.add(key)
            related_by_owner[key] = related
        if declared_owners != actual_owners:
            raise ValueError(f"artifact endpoint ownership is contradictory: {endpoint_id}")

        method = endpoint_payload.get("method")
        path = endpoint_payload.get("path")
        if not isinstance(method, str) or not isinstance(path, str):
            raise ValueError(f"artifact endpoint transport is invalid: {endpoint_id}")
        resolve_application_route_path(path, base_url)
        options = endpoint_payload.get("options", {})
        if not isinstance(options, Mapping):
            raise ValueError(f"artifact endpoint options are invalid: {endpoint_id}")
        for owner_id, method_name in sorted(actual_owners):
            owner_model = models.get(owner_id)
            if owner_model is None:
                raise ValueError(f"artifact endpoint owner is not a model: {owner_id}")
            authored_route = _artifact_authored_route(owner_model, method_name)
            related = related_by_owner[(owner_id, method_name)]
            doc = {
                "summary": endpoint_payload.get("summary"),
                "description": endpoint_payload.get("description"),
                "tags": list(endpoint_payload.get("tags") or []),
            }
            routes.append(
                MetadataRoute(
                    id=endpoint_id,
                    owner=owner_model.name,
                    owner_id=owner_id,
                    path=path,
                    http_method=method.upper(),
                    method_name=method_name,
                    authored_route=authored_route,
                    type_info={
                        "request_schema": endpoint_payload.get("request_schema"),
                        "response_schema": endpoint_payload.get("response_schema"),
                        "stream_item_schema": endpoint_payload.get("stream_item_schema"),
                        "response_transport": endpoint_payload.get("response_transport"),
                        "success_status": endpoint_payload.get("success_status"),
                        "init_schema": related.get("init_schema"),
                        "result_schema": related.get("result_schema"),
                    },
                    options=dict(options),
                    doc=doc,
                    stack_name=owner_id,
                    raw=endpoint_payload,
                )
            )

    artifacts = MetadataArtifacts(
        router=(
            dict(payload.get("router", {})) if isinstance(payload.get("router"), Mapping) else {}
        ),
        models={str(key): dict(value) for key, value in models_raw.items()},
        openapi=(
            dict(payload.get("openapi", {})) if isinstance(payload.get("openapi"), Mapping) else {}
        ),
        stacks={str(key): dict(value) for key, value in stacks_raw.items()},
        runtime_topology=(
            dict(payload.get("runtime_topology", {}))
            if isinstance(payload.get("runtime_topology"), Mapping)
            else {}
        ),
        client=(
            dict(payload.get("client", {})) if isinstance(payload.get("client"), Mapping) else {}
        ),
        devtools_view=(
            dict(payload.get("devtools_view", {}))
            if isinstance(payload.get("devtools_view"), Mapping)
            else {}
        ),
    )
    return MetadataSnapshot(
        config={},
        models=models,
        routes=tuple(routes),
        stacks=stacks,
        source=source,
        artifacts=artifacts,
        base_url=base_url,
        application_id=application_id.strip(),
        application_root=application_root,
    )


__all__ = [
    "MetadataSource",
    "MetadataArtifacts",
    "MetadataDiagnostic",
    "MetadataField",
    "MetadataModel",
    "MetadataRoute",
    "MetadataStack",
    "MetadataSnapshot",
    "metadata_snapshot_from_artifact_v3",
    "metadata_snapshot_from_config",
]
