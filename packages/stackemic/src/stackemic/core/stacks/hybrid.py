"""
Hybrid - Multi-primary Stack composition.

Allows combining multiple Stacks with merged configuration.
"""

from __future__ import annotations

import hashlib
import logging
from typing import Any, Callable, Dict, List, Optional, Tuple, Type, cast

from ..contracts.config import ConfigGraph, StackSpec
from ..contracts.docs import class_doc_payload

logger = logging.getLogger(__name__)


def Hybrid(*stacks: Type) -> Type:
    """
    Merge the configuration of multiple Stacks into one graph, to read it.

    An application takes the Stacks themselves, ``stacks=[Users, Orders]``. For one
    Stack with endpoints that use several models, subclass ``Stack(User, Order)``.

    Usage:
        graph = Hybrid(Users, Orders).get_config()
        [route.path for route in graph.routes]

    Args:
        *stacks: Stack classes to combine

    Returns:
        A new Hybrid class with merged configuration
    """
    if not stacks:
        raise ValueError("Hybrid requires at least one Stack")

    scope_source = "|".join(str(getattr(stack, "_stack_scope_id", "") or "") for stack in stacks)
    hybrid_scope_id = f"hybrid_{hashlib.sha1(scope_source.encode()).hexdigest()[:12]}"

    # Collect all models from all stacks
    all_models: List[Type] = []
    for stack in stacks:
        if hasattr(stack, "get_models"):
            all_models.extend(stack.get_models())
        elif hasattr(stack, "_factory_models"):
            all_models.extend(stack._factory_models)

    class _HybridBase:
        _stack_scope_id = hybrid_scope_id
        """Base class for Hybrid composition."""

        _factory_stacks: Tuple[Type, ...] = stacks
        _all_models: List[Type] = all_models
        _config_cache: Optional[ConfigGraph] = None

        @classmethod
        def get_stacks(cls) -> Tuple[Type, ...]:
            """Get all Stacks in this Hybrid."""
            return stacks

        @classmethod
        def get_models(cls) -> List[Type]:
            """Get all models from all Stacks."""
            return all_models

        @classmethod
        def get_primary_basemodel(cls) -> Optional[Type]:
            """Get the primary model (first model of first Stack)."""
            if stacks and hasattr(stacks[0], "get_primary_basemodel"):
                return cast(Optional[Type], stacks[0].get_primary_basemodel())
            if all_models:
                return all_models[0]
            return None

        @classmethod
        def get_injected_models(cls) -> Dict[str, Type]:
            """Get all models as a name -> class mapping."""
            return {m.__name__: m for m in all_models}

        @classmethod
        def get_config(cls) -> ConfigGraph:
            """
            Get the merged configuration graph.

            Combines configurations from all Stacks.
            """
            if cls._config_cache is not None:
                return cls._config_cache.clone()

            config = ConfigGraph()

            # Merge configs from each Stack
            for stack in stacks:
                if hasattr(stack, "get_config"):
                    stack_config = stack.get_config()

                    # Merge models
                    for spec in stack_config.models.values():
                        config.add_model(spec)

                    for route in stack_config.routes:
                        config.add_route(route)

                    for job in stack_config.iter_jobs():
                        config.add_job(job, stack_config.get_job_handler(job.id))

                    for item in stack_config.iter_network_tasks():
                        config.add_network_task(
                            item, stack_config.get_network_task_handler(item.id)
                        )

                    # Merge stacks
                    for spec in stack_config.stacks.values():
                        config.add_stack(spec)

            # Add hybrid stack spec
            primary_model = cls.get_primary_basemodel()
            stack_spec = StackSpec(
                name=cls.__name__,
                doc=class_doc_payload(cls),
                primary=primary_model.__name__ if primary_model else "",
                models=[m.__name__ for m in all_models],
                stack_scope_id=hybrid_scope_id,
            )
            config.add_stack(stack_spec)

            # Recompute hash after merging
            config.hash = config._compute_hash()

            cls._config_cache = config
            return config.clone()

        @classmethod
        def compute_hash(cls) -> str:
            """Compute stable hash of the Hybrid configuration."""
            config = cls.get_config()
            return config.hash

        @classmethod
        def invalidate_cache(cls) -> None:
            """Invalidate the configuration cache."""
            cls._config_cache = None

    return _HybridBase


def merge_configs(*configs: ConfigGraph) -> ConfigGraph:
    """
    Merge multiple ConfigGraphs into one.

    Args:
        *configs: ConfigGraph instances to merge

    Returns:
        Merged ConfigGraph
    """
    merged = ConfigGraph()

    for config in configs:
        # Merge models
        for spec in config.models.values():
            merged.add_model(spec)

        for route in config.routes:
            merged.add_route(route)

        for job in config.iter_jobs():
            merged.add_job(job, cast(Callable[..., Any], config.get_job_handler(job.id)))

        for item in config.iter_network_tasks():
            merged.add_network_task(
                item, cast(Callable[..., Any], config.get_network_task_handler(item.id))
            )

        # Merge stacks
        for stack_spec in config.stacks.values():
            merged.add_stack(stack_spec)

    # Recompute hash
    merged.hash = merged._compute_hash()

    return merged
