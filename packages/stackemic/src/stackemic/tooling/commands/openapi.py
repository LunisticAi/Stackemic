"""OpenAPI command handlers."""

from __future__ import annotations

import json
from typing import Any

from .catalog.openapi import generate_openapi_document
from .loader import _import_stack_and_models

generate_openapi = generate_openapi_document


def handle_openapi(args: Any) -> int:
    if args.openapi_cmd != "emit":
        return 1
    stack_factory, models = _import_stack_and_models(args.module, args.stack_factory, args.models)
    openapi_dict = generate_openapi(
        stack_factory,
        models,
        base_url=args.base_url,
        strict_query=bool(getattr(args, "strict_query", False)),
        strict_body=bool(getattr(args, "strict_body", False)),
    )
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(openapi_dict, fh, indent=2)
    print(f"Wrote {args.out}")
    return 0
