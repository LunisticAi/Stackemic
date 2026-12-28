from __future__ import annotations

from typing import Any, Iterable, Mapping

from stackemic.core.stacks.identity import PublicNames

from .catalog_build import build_model_catalog as _build_model_catalog
from .catalog_build import build_stack_catalog as _build_stack_catalog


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
        _build_model_catalog(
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
        _build_stack_catalog(
            stack_factory,
            stack_targets,
            base_url=base_url,
            openapi=openapi,
            router=router,
            names=names,
        )
    )
