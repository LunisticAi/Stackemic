from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Iterable

from stackemic.core.stacks.identity import PublicNames
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.codegen.catalog.runtime_project import build_runtime_project_ref

from .client_generation.artifact_service import (
    build_model_catalog,
    build_openapi_payload,
    build_router_payload,
    build_stack_catalog,
)
from .client_generation.export.endpoints import reject_shared_endpoint_ids
from .payloads import build_router_from_config, model_id, resolve_base_url
from .state import (
    claim_cache_entry,
    clear_runtime_cache,
    mark_cache_done,
    release_cache_entry,
)
from .writer import write_artifacts

logger = logging.getLogger(__name__)


def ensure_runtime_cache(
    stack_factory: Any,
    models: Iterable[Any],
    *,
    project_key: str,
    project_root: Path,
    base_url: str = "",
    force: bool = True,
    config_graph: Any | None = None,
    mapping_targets: Iterable[Any] | None = None,
    stack_targets: Iterable[Any] | None = None,
    runtime_instance: Any | None = None,
    export_context: bool = True,
) -> None:
    models_list = list(models)
    names = getattr(runtime_instance, "public_names", None) or PublicNames()
    if runtime_instance is not None:
        config_graph = runtime_instance.config
        if not callable(getattr(config_graph, "iter_routes", None)):
            raise RuntimeError("Runtime artifacts require the canonical configuration graph.")
    runtime_ref = build_runtime_project_ref(
        project_key=project_key,
        project_root=project_root,
    )
    base_url = resolve_base_url(base_url)

    cache_key = (runtime_ref.key, frozenset(model_id(model) for model in models_list), base_url)
    claim, skip_reason = claim_cache_entry(cache_key, force=force)
    if claim is None:
        logger.debug(
            "ensure_runtime_cache skipped",
            extra={"project_key": runtime_ref.key, "reason": skip_reason},
        )
        return

    try:
        from stackemic.core.stacks import get_surfaces as _get_surfaces

        stack_models = list(models_list)
        catalog_targets = (
            list(mapping_targets) if mapping_targets is not None else list(stack_models)
        )
        stack_catalog_targets = (
            list(stack_targets) if stack_targets is not None else list(stack_models)
        )

        if config_graph is not None and hasattr(config_graph, "iter_routes"):
            preferred_primary = None
            if catalog_targets:
                preferred_primary = names.name(catalog_targets[0])
            reject_shared_endpoint_ids(config_graph.iter_routes())
            router = build_router_from_config(config_graph, preferred_primary=preferred_primary)
        else:
            try:

                def _is_primary_basemodel(cls: Any) -> bool:
                    try:
                        return (
                            hasattr(cls, "get_config")
                            or hasattr(cls, "__tablename__")
                            or ("StackemicModel" in str(getattr(cls, "__bases__", ())))
                        )
                    except Exception:
                        return False

                primary_bases = [model for model in stack_models if _is_primary_basemodel(model)]
                signature = tuple(sorted(model_id(model) for model in primary_bases))
                _get_surfaces(signature)
            except Exception:
                pass

            router = build_router_payload(
                stack_factory,
                stack_models,
                base_url=base_url,
                export_context=export_context,
            )

        openapi_models = catalog_targets if config_graph is not None else stack_models
        openapi = build_openapi_payload(
            stack_factory,
            openapi_models,
            base_url=base_url,
            exclude_surfaces=None,
            adapter="auto",
            strict_query=False,
            strict_body=False,
            config_graph=config_graph,
            export_context=export_context,
        )

        model_catalog = build_model_catalog(
            stack_factory,
            mapping_targets=catalog_targets,
            base_url=base_url,
            openapi=openapi,
            router=router,
            mount_prefix=str(getattr(runtime_instance, "prefix", "") or ""),
            names=names,
        )
        stack_catalog = build_stack_catalog(
            stack_factory,
            stack_targets=stack_catalog_targets,
            base_url=base_url,
            openapi=openapi,
            router=router,
            names=names,
        )

        write_artifacts(
            runtime_ref.key,
            model_catalog,
            router,
            openapi,
            stack_catalog,
            runtime_ref.project_root,
            runtime_instance=runtime_instance,
        )

        mark_cache_done(cache_key, claim)

        out_dir = get_project_cache_dir_by_key(runtime_ref.key)
        logger.info(
            "runtime cache updated",
            extra={
                "project_key": runtime_ref.key,
                "project_root": str(runtime_ref.project_root),
                "output_dir": str(out_dir),
            },
        )
    except Exception as exc:
        raise RuntimeError(f"runtime cache generation failed: {exc}") from exc
    finally:
        release_cache_entry(cache_key, claim)


__all__ = ["ensure_runtime_cache", "clear_runtime_cache"]
