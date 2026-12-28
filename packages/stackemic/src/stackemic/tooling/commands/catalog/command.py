"""Catalog command entrypoint (thin coordinator)."""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

from stackemic.runtime.codegen.artifacts.client_generation.export.catalog_payload import (
    build_model_catalog,
    build_stack_catalog,
)
from stackemic.runtime.codegen.artifacts.client_generation.export.openapi_payload import (
    build_openapi_payload,
)
from stackemic.runtime.codegen.artifacts.client_generation.export.router_payload import (
    build_router_payload,
)

from .openapi import generate_openapi_document
from .render import generate_markdown_for_stack


def _collect_model_catalog(
    stack_factory: Any,
    mapping_targets: Iterable[Any],
    *,
    base_url: str = "",
    openapi: Mapping[str, Any] | None = None,
    router: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return build_model_catalog(
        stack_factory,
        mapping_targets=mapping_targets,
        base_url=base_url,
        openapi=openapi,
        router=router,
    )


def _collect_stack_catalog(
    stack_factory: Any,
    *,
    stack_targets: Iterable[Any],
    base_url: str = "",
    openapi: Mapping[str, Any] | None = None,
    router: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return build_stack_catalog(
        stack_factory,
        stack_targets=stack_targets,
        base_url=base_url,
        openapi=openapi,
        router=router,
    )


def _generate_openapi(
    stack_factory: Any,
    models: list[Any],
    *,
    base_url: str = "",
    exclude_surfaces: Optional[Iterable[str]] = None,
    adapter: str = "auto",
    strict_query: bool = False,
    strict_body: bool = False,
    export_context: bool = False,
    config_graph: Any | None = None,
) -> dict[str, Any]:
    return build_openapi_payload(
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


def generate_json_for_stack(
    stack_factory: Any,
    models: list[Any],
    *,
    base_url: str = "",
    ignore_models: Optional[Iterable[str]] = None,
    export_context: bool = False,
) -> dict[str, Any]:
    return build_router_payload(
        stack_factory,
        models,
        base_url=base_url,
        ignore_models=ignore_models,
        export_context=export_context,
    )


__all__ = [
    "_collect_model_catalog",
    "_collect_stack_catalog",
    "_generate_openapi",
    "generate_openapi_document",
    "generate_json_for_stack",
    "generate_markdown_for_stack",
]
