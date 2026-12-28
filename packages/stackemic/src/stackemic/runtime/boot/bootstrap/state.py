"""Typed state shared by runtime assembly and lifespan startup."""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock
from typing import TYPE_CHECKING, Any, Literal

from stackemic.plugins.sdk import ModelAugmentation, PluginScope, PluginState

if TYPE_CHECKING:
    from stackemic.adapters.sdk import AdapterContext, AdapterOutput, ResolvedAdapterOutputs
    from stackemic.core.contracts.config import ConfigGraph
    from stackemic.core.identity.project import RuntimeProjectRef
    from stackemic.core.models.base import BaseModel
    from stackemic.databases.sdk import DatabaseBuildResult
    from stackemic.runtime.boot.app.composition_resolution import ResolvedFactoryComposition


RuntimeStatus = Literal["assembling", "assembled", "starting", "ready", "failed"]


@dataclass
class RuntimeState:
    composition: ResolvedFactoryComposition | None = None
    database_runtime: DatabaseBuildResult | None = None
    adapter_resolution: ResolvedAdapterOutputs | None = None
    resolved_plugins: list[Any] = field(default_factory=list)
    plugin_states: tuple[PluginState, ...] = ()
    resolved_model_plugins: dict[object, tuple[ModelAugmentation, ...]] = field(
        default_factory=dict
    )
    factory_manifest: list[dict[str, Any]] = field(default_factory=list)
    artefact_catalog: Any = None
    scoped_runtime_plugins: list[tuple[PluginScope, Any, str]] = field(default_factory=list)
    persisted_models: tuple[type[BaseModel], ...] = ()
    runtime_project_ref: RuntimeProjectRef | None = None
    config: ConfigGraph | None = None
    outputs: dict[str, AdapterOutput] = field(default_factory=dict)
    adapter_contexts: dict[str, AdapterContext] = field(default_factory=dict)
    status: RuntimeStatus = "assembling"
    startup_error: BaseException | None = None
    startup_io_complete: bool = False
    lifespan_active: bool = False
    model_differences: int = 0
    startup_facts: dict[str, Any] | None = None
    startup_lock: Lock = field(default_factory=Lock, repr=False)


__all__ = ["RuntimeState", "RuntimeStatus"]
