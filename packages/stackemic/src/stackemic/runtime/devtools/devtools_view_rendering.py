from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence, Set

from ...core.schema.endpoint import schema_to_type_token


def resolve_schema_refs(
    schema: Any, schemas: Dict[str, Any], seen: Optional[Set[str]] = None
) -> Any:
    if seen is None:
        seen = set()

    if schema is None:
        return None

    if isinstance(schema, list):
        return [resolve_schema_refs(item, schemas, set(seen)) for item in schema]

    if not isinstance(schema, dict):
        return schema

    raw_ref = schema.get("$ref")
    if isinstance(raw_ref, str):
        normalized_ref = _normalize_ref_pointer(raw_ref)
        if normalized_ref in seen:
            return {"type": "unknown"}
        target = _resolve_schema_pointer(normalized_ref, schemas)
        if target is None:
            return {"type": "unknown"}
        next_seen = set(seen)
        next_seen.add(normalized_ref)
        return resolve_schema_refs(target, schemas, next_seen)

    return {
        key: resolve_schema_refs(value, schemas, set(seen))
        for key, value in schema.items()
        if key != "$ref"
    }


def _normalize_ref_pointer(ref: str) -> str:
    if not isinstance(ref, str):
        return ""
    raw = ref.strip().replace("~1", "/").replace("~0", "~")
    if not raw.startswith("#/"):
        return ""

    parts = [part for part in raw[2:].split("/") if part]
    if not parts:
        return ""

    if parts[0] == "components":
        parts = parts[1:]
    if parts and parts[0] == "schemas":
        parts = parts[1:]

    return "/".join(parts)


def _resolve_schema_pointer(pointer: str, schemas: Dict[str, Any]) -> Optional[Any]:
    if not pointer:
        return None
    target: Any = schemas
    for part in pointer.split("/"):
        if not isinstance(target, dict):
            return None
        if part not in target:
            return None
        target = target[part]
    return target if isinstance(target, dict) or isinstance(target, list) else target


def _ordered_fields(schema: Dict[str, Any]) -> List[str]:
    required = schema.get("required")
    if isinstance(required, list):
        return [str(item).strip() for item in required if str(item).strip()]

    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return []
    return [str(name).strip() for name in properties.keys() if str(name).strip()]


def _safe_model_name(stack: Dict[str, Any], model_id: str) -> str:
    model_name = str(stack.get("model_name") or "").strip()
    if model_name:
        return model_name

    export_name = str(stack.get("export_name") or "").strip()
    if export_name.endswith("Stack"):
        export_name = export_name[:-5]
    if export_name:
        return export_name

    return model_id.split(":", 1)[-1] if ":" in model_id else model_id


def _websocket_input_example(schema: Any, depth: int = 0) -> Any:
    """Render editable JSON examples for generated subscription inputs."""
    if not isinstance(schema, dict) or depth > 8:
        return None
    for key in ("default", "const"):
        if key in schema:
            return schema[key]
    for key in ("examples", "enum"):
        if schema.get(key):
            return schema[key][0]
    if schema.get("anyOf"):
        return _websocket_input_example(schema["anyOf"][0], depth + 1)
    kind = schema.get("type")
    if kind in ("integer", "number"):
        return schema.get("minimum", 1)
    if kind == "boolean":
        return True
    if kind == "array":
        return [_websocket_input_example(schema.get("items"), depth + 1)]
    if kind == "object":
        return {
            name: _websocket_input_example(value, depth + 1)
            for name, value in schema.get("properties", {}).items()
        }
    return None if kind == "null" else "value"


def render_endpoint_snippets(
    endpoint: Dict[str, Any],
    stacks: Dict[str, Any],
    schemas: Dict[str, Any],
) -> Dict[str, str]:
    if endpoint.get("method") == "WEBSOCKET":
        for stack in stacks.values():
            for name, method in stack.get("methods", {}).items():
                if method.get("endpoint_id") != endpoint["id"]:
                    continue
                export_name = stack["export_name"]
                param_schemas = _collect_param_schema_map(
                    method_meta=method, endpoint=endpoint, schemas=schemas
                )
                arguments = ", ".join(
                    f"{field}: {json.dumps(_websocket_input_example(param_schemas.get(field, {})))}"
                    for field in endpoint.get("path_params", [])
                    + endpoint.get("required_query_params", [])
                )
                return {
                    "javascript": (
                        f'import {{ {export_name} }} from "virtual:stackemic";\n\n'
                        f"const subscription = {export_name}.{name}({{ {arguments} }}, {{\n"
                        "  onMessage: (message) => console.log(message),\n"
                        "});\n\n// On component cleanup:\nsubscription.dispose();"
                    ),
                    "python": "# Connect through a WebSocket client; this endpoint owns a connection.",
                }
        raise ValueError("WebSocket endpoint has no generated stack method")
    scoped_methods = _scoped_methods_for_endpoint(endpoint)
    if not scoped_methods:
        return {
            "javascript": "// No endpoint-scoped snippets available.",
            "python": "# No endpoint-scoped snippets available.",
        }

    js_imports: Set[str] = set()
    python_imports: Dict[str, Set[str]] = {}
    js_calls: List[str] = []
    python_calls: List[str] = []
    seen_js_calls: Set[str] = set()
    seen_python_calls: Set[str] = set()

    fallback_schema = resolve_schema_refs(endpoint.get("request_schema"), schemas)

    for scoped in scoped_methods:
        model_id = scoped["model_id"]
        method_name = scoped["method_name"]
        input_forms = scoped["input_forms"]
        stack = stacks.get(model_id)
        if not isinstance(stack, dict):
            continue
        is_synthetic = _is_synthetic_stack(stack, model_id)

        method_meta = _get_method_meta(stacks, model_id, method_name)
        method_schema = (
            resolve_schema_refs(
                method_meta.get("request_schema") if isinstance(method_meta, dict) else None,
                schemas,
            )
            or fallback_schema
        )

        model_name = _safe_model_name(stack, model_id)
        js_imports.add(model_name)
        if not is_synthetic:
            module = str(stack.get("module") or "app").strip() or "app"
            python_imports.setdefault(module, set()).add(model_name)

        fields = _collect_call_fields(
            method_meta=method_meta,
            endpoint=endpoint,
            request_schema=method_schema,
        )
        path_param_names = _collect_path_param_names(
            method_meta=method_meta,
            endpoint=endpoint,
        )
        param_schemas = _collect_param_schema_map(
            method_meta=method_meta,
            endpoint=endpoint,
            schemas=schemas,
        )
        js_tokens = _build_tokens(
            fields,
            method_schema,
            param_schemas=param_schemas,
            path_param_names=path_param_names,
            language="typescript",
        )
        python_tokens = _build_tokens(
            fields,
            method_schema,
            param_schemas=param_schemas,
            path_param_names=path_param_names,
            language="python",
        )

        for form in input_forms:
            js_call = _build_js_call_for_form(
                model_name,
                method_name,
                js_tokens,
                form=form,
                path_param_names=path_param_names,
            )
            if js_call not in seen_js_calls:
                seen_js_calls.add(js_call)
                js_calls.append(js_call)

            python_call = _build_python_call_for_form(
                model_name,
                method_name,
                python_tokens,
                form=form,
                path_param_names=path_param_names,
            )
            if python_call not in seen_python_calls:
                seen_python_calls.add(python_call)
                python_calls.append(python_call)

    if not js_calls or not python_calls:
        return {
            "javascript": "// No endpoint-scoped snippets available.",
            "python": "# No endpoint-scoped snippets available.",
        }

    js_output = [f"import {{ {', '.join(sorted(js_imports))} }} from 'stackemic'", "", *js_calls]
    python_output = [
        f"from {module} import {', '.join(sorted(models))}"
        for module, models in sorted(python_imports.items())
    ]
    python_output.extend(["", *python_calls])

    return {
        "javascript": "\n".join(js_output).strip(),
        "python": "\n".join(python_output).strip(),
    }


def _collect_call_fields(
    *,
    method_meta: Optional[Dict[str, Any]],
    endpoint: Dict[str, Any],
    request_schema: Any,
) -> List[str]:
    fields: List[str] = []
    seen: Set[str] = set()

    if isinstance(method_meta, dict):
        for key in _as_string_list(method_meta.get("path_params")):
            if key not in seen:
                fields.append(key)
                seen.add(key)
        for key in _as_string_list(method_meta.get("query_params")):
            if key not in seen:
                fields.append(key)
                seen.add(key)
        for key in _as_string_list(method_meta.get("pathParams")):
            if key not in seen:
                fields.append(key)
                seen.add(key)
        for key in _as_string_list(method_meta.get("queryParams")):
            if key not in seen:
                fields.append(key)
                seen.add(key)

    for key in _as_string_list(endpoint.get("path_params")):
        if key not in seen:
            fields.append(key)
            seen.add(key)
    for key in _as_string_list(endpoint.get("query_params")):
        if key not in seen:
            fields.append(key)
            seen.add(key)
    for key in _as_string_list(endpoint.get("pathParams")):
        if key not in seen:
            fields.append(key)
            seen.add(key)
    for key in _as_string_list(endpoint.get("queryParams")):
        if key not in seen:
            fields.append(key)
            seen.add(key)

    if isinstance(request_schema, dict):
        props = request_schema.get("properties")
        if isinstance(props, dict):
            for key in _ordered_fields(request_schema):
                if key in props and key not in seen:
                    fields.append(key)
                    seen.add(key)
            for key in props.keys():
                if key not in seen:
                    fields.append(str(key))
                    seen.add(str(key))

    return fields


def _coerce_param_schema_map(raw: Any, *, schemas: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    for key, value in raw.items():
        name = str(key).strip()
        if not name or not isinstance(value, dict):
            continue
        out[name] = resolve_schema_refs(value, schemas)
    return out


def _collect_param_schema_map(
    *,
    method_meta: Optional[Dict[str, Any]],
    endpoint: Dict[str, Any],
    schemas: Dict[str, Any],
) -> Dict[str, Any]:
    merged: Dict[str, Any] = {}
    if isinstance(method_meta, dict):
        merged.update(
            _coerce_param_schema_map(method_meta.get("path_param_schemas"), schemas=schemas)
        )
        merged.update(
            _coerce_param_schema_map(method_meta.get("query_param_schemas"), schemas=schemas)
        )
        merged.update(
            _coerce_param_schema_map(method_meta.get("pathParamSchemas"), schemas=schemas)
        )
        merged.update(
            _coerce_param_schema_map(method_meta.get("queryParamSchemas"), schemas=schemas)
        )
    merged.update(_coerce_param_schema_map(endpoint.get("path_param_schemas"), schemas=schemas))
    merged.update(_coerce_param_schema_map(endpoint.get("query_param_schemas"), schemas=schemas))
    merged.update(_coerce_param_schema_map(endpoint.get("pathParamSchemas"), schemas=schemas))
    merged.update(_coerce_param_schema_map(endpoint.get("queryParamSchemas"), schemas=schemas))
    return merged


def _collect_path_param_names(
    *,
    method_meta: Optional[Dict[str, Any]],
    endpoint: Dict[str, Any],
) -> Set[str]:
    out: Set[str] = set()
    if isinstance(method_meta, dict):
        for key in _as_string_list(method_meta.get("path_params")):
            out.add(key)
        for key in _as_string_list(method_meta.get("pathParams")):
            out.add(key)
    for key in _as_string_list(endpoint.get("path_params")):
        out.add(key)
    for key in _as_string_list(endpoint.get("pathParams")):
        out.add(key)
    return out


def _build_request_schema_from_endpoint_inputs(
    endpoint: Dict[str, Any],
    schemas: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    properties: Dict[str, Any] = {}
    required: List[str] = []
    seen: Set[str] = set()

    path_param_schemas = _coerce_param_schema_map(
        endpoint.get("path_param_schemas"), schemas=schemas
    )
    query_param_schemas = _coerce_param_schema_map(
        endpoint.get("query_param_schemas"), schemas=schemas
    )

    for name in _as_string_list(endpoint.get("path_params")):
        if name in seen:
            continue
        seen.add(name)
        properties[name] = path_param_schemas.get(name, {"type": "string"})
        required.append(name)

    for name in _as_string_list(endpoint.get("query_params")):
        if name in seen:
            continue
        seen.add(name)
        properties[name] = query_param_schemas.get(name, {"type": "string"})

    if not properties:
        return None

    schema: Dict[str, Any] = {
        "type": "object",
        "properties": properties,
    }
    if required:
        schema["required"] = required
    return schema


def _build_tokens(
    fields: Sequence[str],
    schema: Any,
    *,
    param_schemas: Optional[Dict[str, Any]] = None,
    path_param_names: Optional[Set[str]] = None,
    language: str,
) -> List[str]:
    props = schema.get("properties") if isinstance(schema, dict) else None
    param_schemas = param_schemas if isinstance(param_schemas, dict) else {}
    path_param_names = path_param_names if isinstance(path_param_names, set) else set()
    out: List[str] = []
    for field in fields:
        js_like = language in {"js", "javascript", "typescript"}
        token = "unknown" if js_like else "Any"
        if isinstance(props, dict) and field in props:
            token = schema_to_type_token(props[field], language=language)
        elif field in param_schemas:
            token = schema_to_type_token(param_schemas[field], language=language)
        elif field in path_param_names:
            token = "string" if js_like else "str"
        if language == "python":
            out.append(f"{field}={token}")
        else:
            out.append(f"{field}: {token}")
    return out


def _is_synthetic_stack(stack: Dict[str, Any], model_id: str) -> bool:
    module = str(stack.get("module") or "").strip()
    return module == "runtime.synthetic" or str(model_id).startswith("runtime.synthetic:")


def _build_js_call(
    model_name: str, method_name: str, tokens: Sequence[str], *, has_args: bool
) -> str:
    if not has_args:
        return f"await {model_name}.{method_name}();"
    return f"await {model_name}.{method_name}({{ {', '.join(tokens)} }});"


def _build_python_call(
    model_name: str, method_name: str, tokens: Sequence[str], *, has_args: bool
) -> str:
    if not has_args:
        return f"{model_name}.{method_name}()"
    return f"{model_name}.{method_name}({', '.join(tokens)})"


def _build_js_call_for_form(
    model_name: str,
    method_name: str,
    tokens: Sequence[str],
    *,
    form: str,
    path_param_names: Set[str],
) -> str:
    del form, path_param_names
    return _build_js_call(model_name, method_name, tokens, has_args=bool(tokens))


def _build_python_call_for_form(
    model_name: str,
    method_name: str,
    tokens: Sequence[str],
    *,
    form: str,
    path_param_names: Set[str],
) -> str:
    del form, path_param_names
    return _build_python_call(model_name, method_name, tokens, has_args=bool(tokens))


def _get_method_meta(stacks: Dict[str, Any], model_id: str, method_name: str) -> Dict[str, Any]:
    stack = stacks.get(model_id)
    if not isinstance(stack, dict):
        return {}
    methods = stack.get("methods")
    if not isinstance(methods, dict):
        return {}
    method_meta = methods.get(method_name)
    return method_meta if isinstance(method_meta, dict) else {}


def _scoped_methods_for_endpoint(endpoint: Dict[str, Any]) -> List[Dict[str, Any]]:
    methods: List[Dict[str, Any]] = []
    seen: Set[str] = set()
    for method in _as_related_methods(endpoint.get("related_methods")):
        model_id = str(method.get("model_id") or method.get("modelId") or "").strip()
        method_name = str(method.get("method_name") or method.get("methodName") or "").strip()
        if not model_id or not method_name:
            continue
        pair_key = f"{model_id}::{method_name}"
        if pair_key in seen:
            continue
        seen.add(pair_key)
        methods.append(
            {
                "model_id": model_id,
                "method_name": method_name,
                "input_forms": ["default"],
            }
        )

    return methods


def _as_related_methods(raw: Any) -> List[Dict[str, Any]]:
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _as_string_list(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]
