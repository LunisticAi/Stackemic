from __future__ import annotations

from typing import Any, Iterable, Optional

from .openapi_build import build_openapi as _build_openapi


def build_openapi_payload(
    stack_factory: Any,
    models: list[Any],
    *,
    base_url: str = "",
    exclude_surfaces: Optional[Iterable[str]] = None,
    adapter: str = "auto",
    strict_query: bool = False,
    strict_body: bool = False,
    config_graph: Any | None = None,
    export_context: bool = False,
) -> dict[str, Any]:
    return dict(
        _build_openapi(
            stack_factory,
            models,
            base_url=base_url,
            exclude_surfaces=exclude_surfaces,
            adapter=adapter,
            strict_query=strict_query,
            strict_body=strict_body,
            config_graph=config_graph,
            export_context=export_context,
        )
    )
