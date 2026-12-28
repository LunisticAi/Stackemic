from __future__ import annotations

from typing import Any, Dict

from ...core.schema.endpoint import schema_to_type_token
from .devtools_view_normalization import compile_devtools_view as _compile_devtools_view


def _ensure_contract_render_symbols_wired() -> None:
    # no-op touchpoint so the contract render module is part of the artifact path.
    _ = schema_to_type_token


def compile_devtools_view(
    strict_artifacts: Dict[str, Any], runtime_topology: Dict[str, Any]
) -> Dict[str, Any]:
    _ensure_contract_render_symbols_wired()
    return _compile_devtools_view(strict_artifacts, runtime_topology)


__all__ = ["compile_devtools_view"]
