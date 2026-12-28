from __future__ import annotations

from typing import Any, Dict, Tuple, cast

from .endpoints import canonical_route, collect_path_params


def _strip_base(path: str, base_url: str) -> str:
    base = (base_url or "").rstrip("/")
    if base and path.startswith(base + "/"):
        return path[len(base) :]
    return path


def _route_key(spec: Dict[str, Any], base_url: str) -> Tuple[str, str]:
    http_method = str(spec.get("method") or "").upper()
    path = canonical_route(_strip_base(str(spec.get("path") or ""), base_url))
    return http_method, path


def augment_endpoint_registry_with_surfaces(
    endpoint_registry: Dict[str, Dict[str, Any]],
    router: Dict[str, Any] | None,
    base_url: str,
) -> Dict[str, Dict[str, Any]]:
    if not isinstance(router, dict):
        return endpoint_registry

    present: set[tuple[str, str]] = set()
    for spec in endpoint_registry.values():
        if isinstance(spec, dict):
            present.add((str(spec.get("method") or "").upper(), canonical_route(spec.get("path"))))

    surfaces_raw = router.get("surfaces")
    surfaces = cast(list[Any], surfaces_raw) if isinstance(surfaces_raw, list) else []
    for surf in surfaces:
        if not isinstance(surf, dict):
            continue
        name = surf.get("name") or surf.get("route") or "Surface"
        methods_raw = surf.get("methods")
        methods = cast(Dict[str, Any], methods_raw) if isinstance(methods_raw, dict) else {}
        for method_name, meta in methods.items():
            if not isinstance(meta, dict):
                continue
            http = str((meta.get("http_method") or meta.get("method") or "GET")).upper()
            raw_path = str(meta.get("path") or "")
            if not raw_path:
                route_base = str(surf.get("route") or "").strip()
                seg = str(meta.get("route") or method_name)
                raw_path = (f"/{route_base}" if route_base else "") + (
                    f"/{seg}" if seg and seg != "/" else ""
                )
            canonical = canonical_route(_strip_base(raw_path, base_url))
            key = (http, canonical)
            if key in present:
                continue
            present.add(key)
            endpoint_id = f"surface.{name}.{method_name}"
            endpoint_registry[endpoint_id] = {
                "id": endpoint_id,
                "method": http,
                "path": canonical,
                "summary": None,
                "tags": [],
                "pathParams": collect_path_params(canonical),
                "queryParams": [],
                "pathParamSchemas": {},
                "queryParamSchemas": {},
                "hasBody": http in {"POST", "PUT", "PATCH"},
                "successStatus": None,
                "requestSchema": None,
                "requestRequired": False,
                "responseSchema": None,
                "responseTransport": "json",
                "streamItemSchema": None,
            }
    return endpoint_registry


def annotate_endpoint_options(
    endpoint_registry: Dict[str, Dict[str, Any]],
    router: Dict[str, Any] | None,
    base_url: str,
) -> Dict[str, Dict[str, Any]]:
    if not isinstance(router, dict):
        return endpoint_registry

    lookup: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def _ingest_methods(methods: Dict[str, Any] | None) -> None:
        if not isinstance(methods, dict):
            return
        for spec in methods.values():
            if not isinstance(spec, dict):
                continue
            http = str((spec.get("http_method") or spec.get("method") or "GET")).upper()
            raw_path = str(spec.get("path") or "")
            if not raw_path:
                continue
            canonical = canonical_route(_strip_base(raw_path, base_url))
            options_raw = spec.get("options")
            options = cast(Dict[str, Any], options_raw) if isinstance(options_raw, dict) else {}
            if spec.get("stream") is True and not options.get("stream"):
                options = dict(options)
                options["stream"] = True
            lookup[(http, canonical)] = options

    primary = router.get("primary") if isinstance(router.get("primary"), dict) else None
    if primary:
        _ingest_methods(primary.get("methods"))
    companions_raw = router.get("companions")
    companions = cast(list[Any], companions_raw) if isinstance(companions_raw, list) else []
    for companion in companions:
        if isinstance(companion, dict):
            _ingest_methods(companion.get("methods"))
    surfaces_raw = router.get("surfaces")
    surfaces = cast(list[Any], surfaces_raw) if isinstance(surfaces_raw, list) else []
    for surface in surfaces:
        if isinstance(surface, dict):
            _ingest_methods(surface.get("methods"))

    for endpoint_id, spec in list(endpoint_registry.items()):
        if not isinstance(spec, dict):
            continue
        options = lookup.get(_route_key(spec, base_url))
        if options:
            entry = dict(spec)
            entry["options"] = {k: v for k, v in options.items() if v not in (None, [], {})}
            endpoint_registry[endpoint_id] = entry
    return endpoint_registry


def annotate_endpoint_router_docs(
    endpoint_registry: Dict[str, Dict[str, Any]],
    router: Dict[str, Any] | None,
    base_url: str,
) -> Dict[str, Dict[str, Any]]:
    if not isinstance(router, dict):
        return endpoint_registry

    lookup: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def _ingest_methods(methods: Dict[str, Any] | None) -> None:
        if not isinstance(methods, dict):
            return
        for spec in methods.values():
            if not isinstance(spec, dict):
                continue
            http = str((spec.get("http_method") or spec.get("method") or "GET")).upper()
            raw_path = str(spec.get("path") or "")
            if not raw_path:
                continue
            canonical = canonical_route(_strip_base(raw_path, base_url))
            doc = spec.get("doc") if isinstance(spec.get("doc"), dict) else None
            if doc is not None:
                lookup[(http, canonical)] = doc

    primary = router.get("primary") if isinstance(router.get("primary"), dict) else None
    if primary:
        _ingest_methods(primary.get("methods"))
    companions_raw = router.get("companions")
    companions = cast(list[Any], companions_raw) if isinstance(companions_raw, list) else []
    for companion in companions:
        if isinstance(companion, dict):
            _ingest_methods(companion.get("methods"))
    constellation_classes_raw = router.get("constellation_classes")
    constellation_classes = (
        cast(list[Any], constellation_classes_raw)
        if isinstance(constellation_classes_raw, list)
        else []
    )
    for constellation_class in constellation_classes:
        if isinstance(constellation_class, dict):
            _ingest_methods(constellation_class.get("methods"))
    surfaces_raw = router.get("surfaces")
    surfaces = cast(list[Any], surfaces_raw) if isinstance(surfaces_raw, list) else []
    for surface in surfaces:
        if isinstance(surface, dict):
            _ingest_methods(surface.get("methods"))

    for endpoint_id, spec in list(endpoint_registry.items()):
        if not isinstance(spec, dict):
            continue
        doc = lookup.get(_route_key(spec, base_url))
        if not doc:
            continue
        entry = dict(spec)
        entry["doc"] = doc
        if entry.get("summary") in (None, "") and isinstance(doc.get("summary"), str):
            entry["summary"] = doc.get("summary")
        if entry.get("description") in (None, "") and isinstance(doc.get("description"), str):
            entry["description"] = doc.get("description")
        doc_tags_raw = doc.get("tags")
        doc_tags = cast(list[Any], doc_tags_raw) if isinstance(doc_tags_raw, list) else []
        if not entry.get("tags") and doc_tags:
            entry["tags"] = [tag for tag in doc_tags if isinstance(tag, str)]
        if not entry.get("examples") and doc.get("examples") is not None:
            entry["examples"] = {"request": None, "responses": {"example": doc.get("examples")}}
        endpoint_registry[endpoint_id] = entry
    return endpoint_registry
