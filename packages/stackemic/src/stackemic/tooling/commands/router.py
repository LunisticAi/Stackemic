"""Router and endpoint command handlers."""

from __future__ import annotations

import json
from typing import Any, Dict

from .catalog import _collect_model_catalog, generate_json_for_stack, generate_markdown_for_stack
from .loader import _import_stack_and_models

collect_model_catalog = _collect_model_catalog


def handle_endpoints(args: Any) -> int:
    stack_factory, models = _import_stack_and_models(args.module, args.stack_factory, args.models)
    if args.json:
        data = generate_json_for_stack(stack_factory, models, base_url=args.base_url)
        with open(args.output, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        print(f"Wrote {args.output}")
        return 0

    markdown = generate_markdown_for_stack(stack_factory, models, base_url=args.base_url)
    with open(args.output, "w", encoding="utf-8") as fh:
        fh.write(markdown)
    print(f"Wrote {args.output}")
    return 0


def _extract_methods(doc: Dict[str, Any]) -> set[str]:
    methods: Dict[str, bool] = {}
    try:
        primary = doc.get("primary", {})
        for key in (primary.get("methods", {}) or {}).keys():
            methods[f"primary:{key}"] = True
    except Exception:
        pass
    try:
        for companion in doc.get("companions", []) or []:
            for key in (companion.get("methods", {}) or {}).keys():
                methods[f"companion:{companion.get('name')}:{key}"] = True
    except Exception:
        pass
    try:
        for constellation_class in doc.get("constellation_classes", []) or []:
            for key in (constellation_class.get("methods", {}) or {}).keys():
                methods[f"class:{constellation_class.get('name')}:{key}"] = True
    except Exception:
        pass
    return set(methods.keys())


def handle_router(args: Any) -> int:
    if args.router_cmd == "build":
        stack_factory, models = _import_stack_and_models(
            args.module, args.stack_factory, args.models
        )
        data = generate_json_for_stack(stack_factory, models, base_url=args.base_url)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        print(f"Wrote {args.out}")
        return 0

    if args.router_cmd == "diff":
        stack_factory, models = _import_stack_and_models(
            args.module, args.stack_factory, args.models
        )
        live = generate_json_for_stack(stack_factory, models, base_url=args.base_url)
        try:
            with open(args.cache, "r", encoding="utf-8") as fh:
                cached = json.load(fh)
        except Exception as exc:
            raise SystemExit(f"router diff: cannot read cache: {exc}") from exc

        live_set = _extract_methods(live)
        cache_set = _extract_methods(cached)
        added = sorted(list(live_set - cache_set))
        removed = sorted(list(cache_set - live_set))
        if not added and not removed:
            print("Router cache matches live config")
            return 0
        if added:
            print("ADDED:")
            for item in added:
                print(f"  {item}")
        if removed:
            print("REMOVED:")
            for item in removed:
                print(f"  {item}")
        return 2

    return 1
