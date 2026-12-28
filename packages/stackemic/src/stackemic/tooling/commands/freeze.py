"""Freeze and validation command handlers."""

from __future__ import annotations

import json
from typing import Any

from ..freeze.spec import build_freeze_spec
from .loader import _import_stack_and_models


def handle_freeze(args: Any) -> int:
    stack_factory, models = _import_stack_and_models(args.module, args.stack_factory, args.models)
    _ = stack_factory  # Stack import validation is intentional side-effect here.
    spec = build_freeze_spec(models)
    with open(args.output, "w", encoding="utf-8") as fh:
        json.dump(spec, fh, indent=2)
    print(f"Wrote {args.output}")
    return 0
