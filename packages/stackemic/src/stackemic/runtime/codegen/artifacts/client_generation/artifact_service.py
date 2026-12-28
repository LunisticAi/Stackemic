from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional

from stackemic.core.stacks.identity import PublicNames

from .export.catalog_payload import (
    build_model_catalog as _collect_model_catalog_impl,
)
from .export.catalog_payload import (
    build_stack_catalog as _collect_stack_catalog_impl,
)
from .export.openapi_payload import build_openapi_payload as _generate_openapi_impl
from .export.router_payload import build_router_payload as _build_router_payload_impl


def build_router_payload(
    stack_factory: Any,
    models: list[Any],
    *,
    base_url: str = "",
    ignore_models: Iterable[str] | None = None,
    export_context: bool = False,
) -> dict[str, Any]:
    return dict(
        _build_router_payload_impl(
            stack_factory,
            models,
            base_url=base_url,
            ignore_models=ignore_models or [],
            export_context=export_context,
        )
    )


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
        _generate_openapi_impl(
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


def build_model_catalog(
    stack_factory: Any,
    mapping_targets: Iterable[Any],
    *,
    base_url: str = "",
    openapi: Mapping[str, Any] | None = None,
    router: Mapping[str, Any] | None = None,
    mount_prefix: str = "",
    names: PublicNames | None = None,
) -> dict[str, Any]:
    return dict(
        _collect_model_catalog_impl(
            stack_factory,
            mapping_targets,
            base_url=base_url,
            openapi=openapi,
            router=router,
            mount_prefix=mount_prefix,
            names=names,
        )
    )


def build_stack_catalog(
    stack_factory: Any,
    stack_targets: Iterable[Any],
    *,
    base_url: str = "",
    openapi: Mapping[str, Any] | None = None,
    router: Mapping[str, Any] | None = None,
    names: PublicNames | None = None,
) -> dict[str, Any]:
    return dict(
        _collect_stack_catalog_impl(
            stack_factory,
            stack_targets,
            base_url=base_url,
            openapi=openapi,
            router=router,
            names=names,
        )
    )


__all__ = [
    "build_openapi_payload",
    "build_model_catalog",
    "build_router_payload",
    "build_stack_catalog",
]
