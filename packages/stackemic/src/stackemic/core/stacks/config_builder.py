"""ConfigGraph construction for generated Stack classes."""

from __future__ import annotations

from typing import Any, Dict, List, Sequence, Type, cast

from ..contracts.config import (
    ConfigGraph,
    FieldSpec,
    JobSpec,
    ModelSpec,
    NetworkTaskSpec,
    RouteOptions,
    RouteSpec,
    StackSpec,
    TypeInfo,
)
from ..contracts.docs import class_doc_payload
from ..contracts.interfaces import declarations_by_interface
from ..contracts.typing import endpoint_type_info, unwrap_field_annotation
from ..execution.policies.normalize import resolve_route_policies
from ..models.decorators import endpoint_is_async, trusted_endpoint_original
from ..models.enums import extract_enums
from ..schema import model_field_contracts
from .identity import default_route_base, public_class_name


def build_route_spec(
    model: Type,
    method_name: str,
    method_info: Dict[str, Any],
    prefix: str = "",
    *,
    stack_name: str | None = None,
    stack_scope_id: str | None = None,
    stack_policy_defaults: Dict[str, Any] | None = None,
    policy_sources: Sequence[Type[Any]] | None = None,
    name_prefix: str = "",
) -> RouteSpec:
    """Build the route of ``method_name``.

    The path comes from ``model``. The magic policies come from ``policy_sources``, in order,
    or from ``model`` alone when it is not given.
    """

    route_base = default_route_base(model, name_prefix=name_prefix)
    route_seg = method_info.get("route")

    if route_seg is None:
        if method_name in ("get", "post", "put", "patch", "delete"):
            path = f"{prefix}/{route_base}"
        else:
            path = f"{prefix}/{route_base}/{method_name}"
    elif route_seg == "":
        path = f"{prefix}/{route_base}"
    else:
        if route_seg.startswith("/"):
            path = f"{prefix}/{route_base}{route_seg}"
        else:
            path = f"{prefix}/{route_base}/{route_seg}"

    while "//" in path:
        path = path.replace("//", "/")

    original_method = method_info.get("original_method")
    if original_method is None:
        original_method = getattr(model, method_name, None)

    type_info_dict = method_info.get("type_info")
    if type_info_dict and isinstance(type_info_dict, dict):
        params_dict = type_info_dict.get("parameters", {})
        if not isinstance(params_dict, dict):
            params_dict = {}
        descriptions_dict = type_info_dict.get("parameter_descriptions", {})
        if not isinstance(descriptions_dict, dict):
            descriptions_dict = {}
        type_info = TypeInfo(
            parameters=dict(params_dict),
            return_type=type_info_dict.get("return_type"),
            parameter_descriptions=dict(descriptions_dict),
        )
    elif original_method:
        type_info = endpoint_type_info(model, original_method)
    else:
        type_info = TypeInfo()

    resolved_policies = resolve_route_policies(
        (model,) if policy_sources is None else policy_sources,
        method_info.get("policies"),
        stack_policies=stack_policy_defaults,
    )
    options = RouteOptions(
        websocket_message_schema=method_info.get("websocket_message_schema"),
        stream=method_info.get("stream", False),
        cache_ttl=method_info.get("cache_ttl"),
        max_body_bytes=method_info.get("max_body_bytes"),
        is_async=endpoint_is_async(original_method) if original_method else False,
        response_status=method_info.get("response_status"),
        strict_query=method_info.get("strict_query", True),
        strict_body=method_info.get("strict_body", True),
        query=method_info.get("query"),
        policies=resolved_policies,
        autostart=tuple(method_info.get("autostart", ()) or ()),
        autostart_scope=str(method_info.get("autostart_scope", "application")),
    )

    metadata_all = method_info.get("metadata", {})
    watchers = metadata_all.get("watchers") if isinstance(metadata_all, dict) else None
    interface_declarations = (
        tuple(metadata_all.get("interfaces", ()) or ()) if isinstance(metadata_all, dict) else ()
    )

    route_spec = RouteSpec(
        id="",
        owner=f"{name_prefix}{model.__name__}",
        owner_model_id=(f"{stack_scope_id or 'global'}:{model.__module__}.{model.__qualname__}"),
        path=path,
        http_method=method_info.get("http_method", "GET"),
        method_name=method_name,
        handler=original_method,
        type_info=type_info,
        options=options,
        doc=method_info.get("doc"),
        interfaces=declarations_by_interface(interface_declarations),
        stack_name=f"{name_prefix}{stack_name}" if stack_name else stack_name,
        stack_scope_id=stack_scope_id,
        name_prefix=name_prefix,
        watchers=watchers,
    )
    if route_spec.returns_file:
        _validate_file_route(route_spec)
    return route_spec


def _validate_file_route(route_spec: RouteSpec) -> None:
    """Reject route options that cannot carry a ``DownloadFile`` body."""
    endpoint = f"{route_spec.owner}.{route_spec.method_name}"
    if route_spec.http_method not in {"GET", "POST"}:
        raise TypeError(f"{endpoint} returns DownloadFile and requires GET or POST.")
    if route_spec.stream:
        raise TypeError(f"{endpoint} returns DownloadFile and cannot use @STREAM.")
    if route_spec.options.cache_ttl is not None:
        raise ValueError(f"{endpoint} returns DownloadFile and cannot use cache_ttl.")
    idempotency = route_spec.policies.get("idempotency")
    if isinstance(idempotency, dict) and idempotency.get("enabled"):
        raise ValueError(f"{endpoint} returns DownloadFile and cannot use idempotency.")
    status = route_spec.options.response_status
    if status is not None and (not 200 <= int(status) < 300 or int(status) == 204):
        raise ValueError(
            f"{endpoint} returns DownloadFile and requires a 2xx response_status other than 204."
        )


def build_model_spec(
    model: Type,
    *,
    stack_scope_id: str | None = None,
    name_prefix: str = "",
) -> ModelSpec:
    tablename = getattr(model, "__tablename__", model.__name__.lower())
    route_base = default_route_base(model, name_prefix=name_prefix)

    artefact_meta = getattr(model, "__stackemic_artefact__", None) or {}
    hotswap = (
        bool(artefact_meta.get("hotswap", False)) if isinstance(artefact_meta, dict) else False
    )

    vector_spec = _vector_spec_for_model(model)

    fields: List[FieldSpec] = []
    local_annotations = getattr(model, "__annotations__", {}) or {}
    for field_name, info in model_field_contracts(model).items():
        if field_name.startswith("_"):
            continue
        if field_name in {"created_at", "updated_at"} and field_name not in local_annotations:
            continue
        fields.append(
            FieldSpec(
                name=field_name,
                type=str(unwrap_field_annotation(info.python_type)),
                required=not info.nullable and not info.has_default,
                constraints=dict(info.constraints),
                description=info.description,
            )
        )

    declared_network = getattr(model, "__network__", None)
    if declared_network is not None:
        from stackemic.mesh.scope import validate_data_scope

        declared_network = validate_data_scope(
            declared_network,
            what=f"model {model.__qualname__}",
            allow_owner=not vector_spec,
        )

    return ModelSpec(
        name=public_class_name(model, name_prefix),
        tablename=tablename,
        qualified_name=f"{model.__module__}.{model.__qualname__}",
        stack_scope_id=stack_scope_id,
        route_base=route_base,
        fields=fields,
        enums=extract_enums(model),
        vector=vector_spec,
        hotswap=hotswap,
        declared_network=declared_network,
    )


def _vector_spec_for_model(model: Type[Any]) -> Dict[str, Any]:
    get_vector_spec = getattr(model, "get_vector_spec", None)
    if not callable(get_vector_spec):
        return {}
    try:
        spec = get_vector_spec()
    except Exception:
        return {}
    return dict(spec) if isinstance(spec, dict) else {}


def _vector_artefact_config_model(
    cls: Type[Any], primary_model: Type[Any] | None
) -> Type[Any] | None:
    if primary_model is None:
        return None
    if getattr(cls, "__stackemic_artefact__", None) is None:
        return None
    if not _vector_spec_for_model(cls):
        return None
    if not getattr(primary_model, "get_vector_spec", None):
        return None
    return cls


def add_model_routes(
    config: ConfigGraph,
    *,
    cls: Type[Any],
    model: Type[Any],
    prefix: str,
    name_prefix: str,
) -> None:
    if not hasattr(model, "get_http_methods"):
        return
    http_methods = model.get_http_methods()

    for method_name, method_info in http_methods.items():
        route_spec = build_route_spec(
            model,
            method_name,
            method_info,
            prefix,
            stack_name=cls.__name__,
            stack_scope_id=getattr(cls, "_stack_scope_id", None),
            stack_policy_defaults=getattr(cls, "_stack_policy_defaults", {}),
            name_prefix=name_prefix,
        )
        config.add_route(route_spec)


def stack_policy_sources(cls: Type[Any]) -> tuple[Type[Any], ...]:
    """Return the classes whose magic policies apply to the methods the stack owns.

    The primary model comes first and the stack class last, so a stack-level ``__auth__``
    overrides the model. This does not depend on ``__route__``.
    """

    primary_model = getattr(cls, "_primary_model", None)
    if (
        isinstance(primary_model, type)
        and primary_model is not cls
        and primary_model.__name__ != "BaseModel"
    ):
        return (primary_model, cls)
    return (cls,)


def add_stack_subclass_routes(
    config: ConfigGraph,
    *,
    cls: Type[Any],
    route_model: Type[Any],
    prefix: str,
    name_prefix: str,
) -> None:
    policy_sources = stack_policy_sources(cls)
    for method_name, method_info in cls._subclass_methods.items():
        route_spec = build_route_spec(
            route_model,
            method_name,
            method_info,
            prefix,
            stack_name=cls.__name__,
            stack_scope_id=getattr(cls, "_stack_scope_id", None),
            stack_policy_defaults=getattr(cls, "_stack_policy_defaults", {}),
            policy_sources=policy_sources,
            name_prefix=name_prefix,
        )
        route_spec = RouteSpec(
            id="",
            owner=f"{name_prefix}{cls.__name__}",
            owner_model_id=(
                f"{route_spec.stack_scope_id or 'global'}:{cls.__module__}.{cls.__qualname__}"
            ),
            path=route_spec.path,
            http_method=route_spec.http_method,
            method_name=route_spec.method_name,
            handler=method_info.get("original_method"),
            type_info=route_spec.type_info,
            options=route_spec.options,
            doc=route_spec.doc,
            interfaces=dict(route_spec.interfaces),
            stack_name=route_spec.stack_name,
            stack_scope_id=route_spec.stack_scope_id,
            name_prefix=name_prefix,
            watchers=route_spec.watchers,
        )
        config.add_route(route_spec)


def add_stack_jobs(config: ConfigGraph, cls: Type[Any]) -> None:
    """Add one ``JobSpec`` for each ``@job`` method of the stack and its owners."""

    owners = (
        *tuple(getattr(cls, "_regular_models", ())),
        *tuple(getattr(cls, "_constellations", ())),
        *tuple(getattr(cls, "_surface_classes", ())),
        cls,
    )
    for owner_model in owners:
        if not isinstance(owner_model, type):
            continue
        get_job_methods = getattr(owner_model, "get_job_methods", None)
        methods = get_job_methods() if callable(get_job_methods) else {}
        for method_name, method_info in methods.items():
            handler = method_info.get("original_method")
            if not callable(handler):
                continue
            handler = trusted_endpoint_original(handler)
            metadata = getattr(handler, "_stackemic_job_metadata", None) or {}
            schedule = metadata.get("schedule")
            config.add_job(
                JobSpec(
                    id=f"{owner_model.__module__}.{owner_model.__qualname__}:{method_name}",
                    owner=owner_model.__name__,
                    method_name=str(method_name),
                    stack_name=cls.__name__,
                    path=f"/__job__/{owner_model.__name__}/{method_name}",
                    stack_scope_id=getattr(cls, "_stack_scope_id", None),
                    schedule=schedule.key if schedule is not None else None,
                    declared_queue=metadata.get("queue"),
                ),
                handler,
            )


def add_stack_network_tasks(config: ConfigGraph, cls: Type[Any]) -> None:
    """Add one ``NetworkTaskSpec`` for each ``@network`` method of the stack and its owners."""

    from stackemic.mesh.leases import validate_network_task_name

    owners = (
        *tuple(getattr(cls, "_regular_models", ())),
        *tuple(getattr(cls, "_constellations", ())),
        *tuple(getattr(cls, "_surface_classes", ())),
        cls,
    )
    for owner_model in owners:
        if not isinstance(owner_model, type):
            continue
        get_network_methods = getattr(owner_model, "get_network_methods", None)
        methods = get_network_methods() if callable(get_network_methods) else {}
        for method_name, method_info in methods.items():
            handler = method_info.get("original_method")
            if not callable(handler):
                continue
            handler = trusted_endpoint_original(handler)
            metadata = getattr(handler, "_stackemic_network_metadata", None) or {}
            name = metadata.get("name") or f"{owner_model.__name__.lower()}.{method_name}"
            validate_network_task_name(name)
            config.add_network_task(
                NetworkTaskSpec(
                    id=f"{owner_model.__module__}.{owner_model.__qualname__}:{method_name}",
                    owner=owner_model.__name__,
                    method_name=str(method_name),
                    stack_name=cls.__name__,
                    path=f"/__network__/{owner_model.__name__}/{method_name}",
                    name=name,
                    stack_scope_id=getattr(cls, "_stack_scope_id", None),
                    permission=metadata.get("permission"),
                    ttl_seconds=float(metadata.get("ttl_seconds", 30.0)),
                    declared_scope=metadata.get("scope"),
                ),
                handler,
            )


def build_stack_config(cls: Type[Any], prefix: str = "", *, name_prefix: str = "") -> ConfigGraph:
    """Build the configuration graph of one stack.

    ``name_prefix`` goes before the class names that the graph publishes: the owner, stack and
    model names, and the route bases that come from a class name. Table names, job names and
    lease names keep the class name.
    """

    def public_name(owner: Type[Any]) -> str:
        return public_class_name(owner, name_prefix)

    stack_cls = cast(Any, cls)
    if (
        not name_prefix
        and stack_cls._config_cache is not None
        and stack_cls._config_cache_prefix == prefix
    ):
        return cast(ConfigGraph, stack_cls._config_cache).clone()

    config = ConfigGraph(defer_hash=True)
    regular_models = tuple(getattr(cls, "_regular_models", ()))
    constellations = tuple(getattr(cls, "_constellations", ()))

    for model in [*regular_models, *constellations]:
        if hasattr(model, "_emit_binding_warnings"):
            model._emit_binding_warnings()

    primary_model = getattr(cls, "_primary_model", None)
    primary_override = None
    if primary_model and primary_model.__name__ == "BaseModel":
        candidate = cls._latest_subclass or cls
        if candidate is not None and (
            hasattr(candidate, "__tablename__") or hasattr(candidate, "__route__")
        ):
            primary_override = candidate
            primary_model = candidate
    vector_artefact_model = (
        None if primary_override is not None else _vector_artefact_config_model(cls, primary_model)
    )

    config_models: list[Type[Any]] = []
    stack_scope_id = getattr(cls, "_stack_scope_id", None)

    for model in regular_models:
        if primary_override is not None and model.__name__ == "BaseModel":
            continue
        config_model = (
            vector_artefact_model
            if model is primary_model and vector_artefact_model is not None
            else model
        )
        config_models.append(config_model)
        config.add_model(
            build_model_spec(config_model, stack_scope_id=stack_scope_id, name_prefix=name_prefix)
        )

    if primary_override is not None:
        config_models.append(primary_override)
        config.add_model(
            build_model_spec(
                primary_override, stack_scope_id=stack_scope_id, name_prefix=name_prefix
            )
        )

    for model in regular_models:
        if primary_override is not None and model.__name__ == "BaseModel":
            continue
        add_model_routes(config, cls=cls, model=model, prefix=prefix, name_prefix=name_prefix)

    for constellation in constellations:
        config.add_model(
            build_model_spec(constellation, stack_scope_id=stack_scope_id, name_prefix=name_prefix)
        )
        add_model_routes(
            config, cls=cls, model=constellation, prefix=prefix, name_prefix=name_prefix
        )

    for surface in cls.get_surfaces():
        if surface is cls:
            continue
        add_model_routes(config, cls=cls, model=surface, prefix=prefix, name_prefix=name_prefix)

    if cls._subclass_methods and primary_model:
        route_model = (
            cls
            if getattr(cls, "__route__", None)
            or (isinstance(primary_model, type) and primary_model.__name__ == "BaseModel")
            else primary_model
        )
        add_stack_subclass_routes(
            config, cls=cls, route_model=route_model, prefix=prefix, name_prefix=name_prefix
        )

    ordered_entries = tuple(getattr(cls, "_stack_ordered_inputs", ()))
    plugin_entries = tuple(getattr(cls, "_stack_plugins", ()))
    stack_spec = StackSpec(
        name=public_name(cls),
        doc=class_doc_payload(cls),
        stack_scope_id=stack_scope_id,
        primary=(
            public_name(vector_artefact_model)
            if vector_artefact_model is not None
            else public_name(primary_model)
            if primary_model
            else ""
        ),
        ingestions=[
            (
                public_name(item.value)
                if isinstance(item.value, type)
                else getattr(item.value, "name", item.value.__class__.__name__)
            )
            for item in ordered_entries
            if item.kind != "primary"
        ],
        models=[public_name(m) for m in config_models],
        constellations=[public_name(c) for c in constellations],
        plugins=[p.name if hasattr(p, "name") else p.__class__.__name__ for p in plugin_entries],
        surfaces=[public_name(s) for s in cls.get_surfaces()],
        policy_defaults=dict(getattr(cls, "_stack_policy_defaults", {}) or {}),
    )
    if primary_override is not None:
        stack_spec.models.append(public_name(primary_override))
    config.add_stack(stack_spec)
    add_stack_jobs(config, cls)
    add_stack_network_tasks(config, cls)
    config.refresh_hash()

    if name_prefix:
        return config
    stack_cls._config_cache = config
    stack_cls._config_cache_prefix = prefix
    return config.clone()
