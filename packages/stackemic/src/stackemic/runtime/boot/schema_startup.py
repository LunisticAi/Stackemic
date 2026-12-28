from __future__ import annotations

from typing import Any

from stackemic.runtime.network.node_state import seed_network_state
from stackemic.runtime.services.schema_management import enforce_schema_management_policy
from stackemic.runtime.services.schema_management.target import (
    collect_application_tables,
    migration_target,
)


def initialize_managed_schema_if_needed(instance: Any) -> int:
    """Upgrade the database in bootstrap mode or verify it, then seed node data and hotswap rows.

    Return how many changes the models have that no revision contains.
    """

    database_runtime = getattr(instance, "database_runtime", None)
    if database_runtime is None:
        raise RuntimeError("Stackemic database runtime is not initialized.")
    model_differences = enforce_schema_management_policy(
        instance,
        target=migration_target(instance),
        models=collect_application_tables(instance),
    )
    network = getattr(instance, "network", None)
    if network is not None:
        seed_network_state(database_runtime.engine, network.node_id)
    registry = getattr(instance, "_hotswap_registry", None)
    if registry is not None:
        registry.startup_upsert(engine=database_runtime.engine)
    return model_differences


__all__ = ["initialize_managed_schema_if_needed"]
