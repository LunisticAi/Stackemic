from __future__ import annotations

from typing import Any, Dict

from .endpoints import VALID_METHODS, canonical_route, pick_json_schema


def first_example_from_content(content: Dict[str, Any] | None) -> Any | None:
    if not isinstance(content, dict):
        return None
    json_entry = content.get("application/json")
    if isinstance(json_entry, dict):
        if "example" in json_entry:
            return json_entry.get("example")
        examples = json_entry.get("examples")
        if isinstance(examples, dict):
            for example in examples.values():
                if isinstance(example, dict) and "value" in example:
                    return example.get("value")
    for entry in content.values():
        if isinstance(entry, dict):
            if "example" in entry:
                return entry.get("example")
            examples = entry.get("examples")
            if isinstance(examples, dict):
                for example in examples.values():
                    if isinstance(example, dict) and "value" in example:
                        return example.get("value")
    return None


def annotate_endpoint_docs_and_errors(
    endpoint_registry: Dict[str, Dict[str, Any]],
    openapi: Dict[str, Any] | None,
    base_url: str,
) -> Dict[str, Dict[str, Any]]:
    def _apply_default_error_contract(entry: Dict[str, Any]) -> Dict[str, Any]:
        options_raw = entry.get("options")
        options = options_raw if isinstance(options_raw, dict) else {}
        current_contract = entry.get("error_contract")
        if isinstance(current_contract, dict):
            contract: Dict[str, Dict[str, Any]] = {}
            for code, detail in current_contract.items():
                if isinstance(detail, dict):
                    contract[str(code)] = dict(detail)
                else:
                    contract[str(code)] = {"description": str(detail or "")}
        else:
            contract = {}

        has_validation = bool(options.get("validation"))
        permissions = options.get("permissions")
        has_permissions = isinstance(permissions, list) and any(
            isinstance(permission, str) for permission in permissions
        )

        if has_validation and "422" not in contract:
            contract["422"] = {"description": "Validation failed"}
        if has_permissions:
            if "401" not in contract:
                contract["401"] = {"description": "Unauthorized"}
            if "403" not in contract:
                contract["403"] = {"description": "Forbidden"}

        entry["error_contract"] = contract
        return entry

    if not isinstance(openapi, dict):
        for endpoint_id, spec in list(endpoint_registry.items()):
            endpoint_registry[endpoint_id] = _apply_default_error_contract(dict(spec))
        return endpoint_registry

    def _strip_base(path: str) -> str:
        base = (base_url or "").rstrip("/")
        if base and path.startswith(base + "/"):
            return path[len(base) :]
        return path

    lookup: Dict[tuple[str, str], str] = {}
    for endpoint_id, spec in endpoint_registry.items():
        if not isinstance(spec, dict):
            continue
        lookup[
            (
                str(spec.get("method") or "").upper(),
                canonical_route(_strip_base(str(spec.get("path") or ""))),
            )
        ] = endpoint_id

    paths = openapi.get("paths")
    if not isinstance(paths, dict):
        return endpoint_registry

    for raw_path, methods in paths.items():
        if not isinstance(methods, dict):
            continue
        canonical_path = canonical_route(_strip_base(str(raw_path)))
        for method, spec in methods.items():
            if not isinstance(method, str) or method.lower() not in VALID_METHODS:
                continue
            if not isinstance(spec, dict):
                continue
            matched_endpoint_id = lookup.get((method.upper(), canonical_path))
            if not matched_endpoint_id or matched_endpoint_id not in endpoint_registry:
                continue
            entry = dict(endpoint_registry[matched_endpoint_id])
            description = (
                spec.get("description") if isinstance(spec.get("description"), str) else None
            )
            if description:
                entry["description"] = description
            examples: Dict[str, Any] = {}
            request_body = (
                spec.get("requestBody") if isinstance(spec.get("requestBody"), dict) else None
            )
            if request_body:
                request_example = first_example_from_content(request_body.get("content"))
                if request_example is not None:
                    examples["request"] = request_example
            responses_raw = spec.get("responses")
            responses = responses_raw if isinstance(responses_raw, dict) else {}
            response_examples: Dict[str, Any] = {}
            error_contract: Dict[str, Any] = {}
            for status, response in responses.items():
                if not isinstance(response, dict):
                    continue
                if isinstance(status, str) and not status.startswith("2"):
                    error: Dict[str, Any] = {}
                    if isinstance(response.get("description"), str):
                        error["description"] = response.get("description")
                    schema = pick_json_schema(response.get("content"))
                    if schema is not None:
                        error["schema"] = schema
                    if error:
                        error_contract[status] = error
                response_example = first_example_from_content(response.get("content"))
                if response_example is not None:
                    response_examples[status] = response_example
            if examples or response_examples:
                payload: Dict[str, Any] = {}
                if "request" in examples:
                    payload["request"] = examples["request"]
                if response_examples:
                    payload["responses"] = response_examples
                if payload:
                    entry["examples"] = payload
            if error_contract:
                entry["error_contract"] = error_contract
            endpoint_registry[matched_endpoint_id] = _apply_default_error_contract(entry)
    return endpoint_registry
