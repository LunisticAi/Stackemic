from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

from .errors import ExportMetadataError
from .state_snapshot import build_runtime_snapshot


def _model_id(model: Any) -> str:
    return f"{getattr(model, '__module__', 'unknown')}:{getattr(model, '__name__', getattr(model, '__class__', object).__name__)}"


def _model_schema_dict(model: Any) -> dict[str, Any]:
    if model is None:
        return {}
    if hasattr(model, "model_json_schema") and callable(getattr(model, "model_json_schema")):
        try:
            payload = model.model_json_schema()
            if isinstance(payload, dict):
                return payload
        except Exception:
            return {}
    if hasattr(model, "schema") and callable(getattr(model, "schema")):
        try:
            payload = model.schema()  # type: ignore[attr-defined]
            if isinstance(payload, dict):
                return payload
        except Exception:
            return {}
    return {}


def _get_config_for_export(model: Any, base_url: str) -> Any:
    try:
        return model.get_config(prefix=base_url)
    except TypeError:
        return model.get_config()


def emit_json_for_stack(
    stack_factory: Any,
    models: list[Any],
    *,
    base_url: str = "",
    ignore_models: Iterable[str] | None = None,
    export_context: bool = False,
) -> dict[str, Any]:
    del export_context
    try:

        def _methods_from_config(model_class: Any, cfg: Any, route_base: str) -> dict[str, Any]:
            methods: dict[str, Any] = {}
            if hasattr(cfg, "iter_routes"):
                for route_spec in cfg.iter_routes():
                    if getattr(route_spec, "owner", None) != model_class.__name__:
                        continue
                    method_name = str(getattr(route_spec, "method_name", "") or "").strip()
                    method_http = str(getattr(route_spec, "http_method", "") or "").upper()
                    path = str(getattr(route_spec, "path", "") or "").strip()
                    if not method_name or not method_http or not path:
                        continue
                    route_doc = getattr(route_spec, "doc", {}) or {}
                    if not isinstance(route_doc, dict):
                        route_doc = {}
                    route_options = getattr(route_spec, "options", None)
                    options_to_dict = getattr(route_options, "to_dict", None)
                    options = options_to_dict() if callable(options_to_dict) else {}
                    methods[method_name] = {
                        "http_method": method_http,
                        "path": path,
                        "options": options,
                        "doc": route_doc or None,
                        "input_schema": None,
                        "output_schema": None,
                    }
                return methods

            for method_name, spec in (cfg.get("http_methods") or {}).items():
                http_method = (spec.get("http_method") or "GET").upper()
                route_seg = spec.get("route") if spec.get("route") is not None else method_name
                if route_seg == "":
                    path = f"{base_url}/{route_base}" if base_url else f"/{route_base}"
                else:
                    path = (
                        f"{base_url}/{route_base}/{route_seg}"
                        if base_url
                        else f"/{route_base}/{route_seg}"
                    )
                input_model = (cfg.get("input_schemas", {}).get(method_name, {}) or {}).get(
                    "pydantic_model"
                )
                output_model = (cfg.get("output_schemas", {}).get(method_name, {}) or {}).get(
                    "pydantic_model"
                )
                methods[str(method_name)] = {
                    "http_method": http_method,
                    "path": path,
                    "options": {
                        k: spec.get(k)
                        for k in (
                            "cache_ttl",
                            "rate_limit",
                            "permissions",
                            "validation",
                            "is_async",
                            "stream",
                            "autostart",
                            "autostart_scope",
                        )
                        if spec.get(k) not in (None, [], {})
                    },
                    "doc": (spec.get("documentation") or (spec.get("metadata") or {}).get("doc"))
                    or None,
                    "input_schema": _model_schema_dict(input_model) or None,
                    "output_schema": _model_schema_dict(output_model) or None,
                }
            return methods

        client, cap_map, restore = build_runtime_snapshot(stack_factory, models)
        stack_class = client.__class__
        stack_config = _get_config_for_export(stack_class, base_url)
        ignored = set(ignore_models or [])

        data: dict[str, Any] = {
            "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "primary": None,
            "companions": [],
            "constellation_classes": [],
            "surfaces": [],
            "capabilities": cap_map,
        }

        primary = (
            stack_class.get_primary_basemodel()
            if hasattr(stack_class, "get_primary_basemodel")
            else None
        )
        if (
            isinstance(stack_class, type)
            and getattr(primary, "__name__", "") == "BaseModel"
            and (
                hasattr(stack_class, "__tablename__")
                or hasattr(stack_class, "__route__")
                or hasattr(stack_class, "__table__")
            )
        ):
            primary = stack_class
        if (
            primary is not None
            and _model_id(primary) not in ignored
            and hasattr(primary, "get_config")
        ):
            cfg = _get_config_for_export(primary, base_url)
            table_name = (cfg.get("table_name") if isinstance(cfg, dict) else None) or getattr(
                primary, "__tablename__", primary.__name__.lower()
            )
            route_base = (
                getattr(primary, "__route__", None)
                or table_name
                or getattr(primary, "__tablename__", primary.__name__.lower())
            )
            methods = _methods_from_config(primary, stack_config, str(route_base))
            data["primary"] = {
                "name": primary.__name__,
                "table": table_name,
                "methods": methods,
            }

        injected = (
            stack_class.get_injected_models() if hasattr(stack_class, "get_injected_models") else {}
        )
        if isinstance(injected, dict):
            for model_name, model_class in injected.items():
                if model_class is primary or not hasattr(model_class, "get_config"):
                    continue
                if _model_id(model_class) in ignored:
                    continue
                cfg = _get_config_for_export(model_class, base_url)
                table_name = (
                    cfg.get("table_name")
                    if isinstance(cfg, dict)
                    else getattr(model_class, "__tablename__", model_class.__name__.lower())
                )
                route_base = (
                    getattr(model_class, "__route__", None)
                    or table_name
                    or getattr(model_class, "__tablename__", model_class.__name__.lower())
                )
                methods = _methods_from_config(model_class, stack_config, str(route_base))
                data["companions"].append(
                    {
                        "name": str(model_name),
                        "table": table_name,
                        "methods": methods,
                    }
                )

        constellation_classes = (
            stack_class.get_constellations() if hasattr(stack_class, "get_constellations") else []
        )
        data["constellation_classes"] = [
            getattr(constellation, "__name__", str(constellation))
            for constellation in (constellation_classes or [])
        ]

        surfaces = list(stack_class.get_surfaces() if hasattr(stack_class, "get_surfaces") else [])
        try:
            from stackemic.core.stacks import (
                get_surfaces as _get_registered_surfaces,  # type: ignore
            )

            signature = tuple(sorted(_model_id(model).replace(":", ".") for model in models))
            for surface in _get_registered_surfaces(signature) or []:
                if surface not in surfaces:
                    surfaces.append(surface)
        except Exception:
            pass
        data["surfaces"] = [
            {
                "name": getattr(surface, "__name__", str(surface)),
                "module": getattr(surface, "__module__", None),
                "route": getattr(surface, "__route__", None)
                or getattr(surface, "__tablename__", None),
            }
            for surface in (surfaces or [])
        ]

        return data
    except ExportMetadataError:
        raise
    except Exception as exc:
        raise ExportMetadataError(
            "Failed to generate JSON export payload.",
            details={"exception_type": type(exc).__name__},
        ) from exc
    finally:
        if "restore" in locals() and callable(restore):
            restore()


__all__ = ["emit_json_for_stack"]
