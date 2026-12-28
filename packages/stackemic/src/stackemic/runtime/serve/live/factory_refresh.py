"""Refreshes one refreshable Factory's surfaces in a running application."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import pickle
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from stackemic.adapters.sdk.adapter import Adapter
from stackemic.adapters.sdk.refresh import (
    FactoryRefreshChange,
    FactoryRoutes,
    PreparedAdapterRefresh,
)
from stackemic.adapters.sdk.routes import is_websocket_route
from stackemic.adapters.sdk.vector_metadata import extract_vector_metadata
from stackemic.core.contracts.config import ConfigGraph, RouteSpec
from stackemic.core.errors import UnavailableInWorkerError
from stackemic.core.factories import FactoryData, FactoryExpansionError
from stackemic.runtime.boot.app.access import validate_route_permissions
from stackemic.runtime.boot.app.assembly import resolve_graph_interfaces
from stackemic.runtime.boot.app.composition_resolution import ExpandedFactory, RefreshableFactory
from stackemic.runtime.boot.app.factory_resolution import expand_factories
from stackemic.runtime.boot.bootstrap.stacks import inherited_disabled_plugins, stack_plugin_states
from stackemic.runtime.codegen.artifacts.catalog import ArtefactCatalog
from stackemic.workers import current_worker

logger = logging.getLogger("stackemic.factories")


@dataclass(frozen=True)
class FactoryRevision:
    factory: str
    revision: int
    fingerprint: str


@dataclass(frozen=True)
class FactoryRefreshReceipt:
    factory: str
    revision: int
    fingerprint: str
    changed: bool
    added: tuple[str, ...]
    removed: tuple[str, ...]
    updated: tuple[str, ...]


class FactoryRefreshFailed(RuntimeError):
    code = "factory_refresh_failed"

    def __init__(
        self,
        *,
        factory: str,
        previous_revision: int,
        previous_fingerprint: str,
        reason: str,
    ) -> None:
        self.factory = factory
        self.previous_revision = previous_revision
        self.previous_fingerprint = previous_fingerprint
        self.reason = reason
        super().__init__(
            f"Factory '{factory}' refresh failed; revision {previous_revision} stays active: "
            f"{reason}"
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": str(self),
            "factory": self.factory,
            "previous_revision": self.previous_revision,
            "previous_fingerprint": self.previous_fingerprint,
            "reason": self.reason,
        }


_DIFFERENT_FACTORIES = (
    "the worker and the running application declare different refreshable Factories; "
    "restart the application runtime."
)
_NO_REVISION_DATA = "the request carried no revision data for a worker that needs it."


class FactoryRevisionMismatch(RuntimeError):
    code = "factory_revision_mismatch"

    def __init__(self, *, factory: str, reason: str) -> None:
        self.factory = factory
        self.reason = reason
        super().__init__(
            f"Factory '{factory}' cannot follow the running application's revision: {reason}"
        )


@dataclass(frozen=True)
class FactoryRevisionSnapshot:
    """One Factory revision as a CLI worker receives it.

    ``data`` is the pickled value ``load()`` returned for that revision, or ``None`` when the
    receiving worker already holds the fingerprint.
    """

    fingerprint: str
    data: bytes | None


def _revision_payload(key: str, data: Any) -> bytes:
    try:
        return pickle.dumps(data, protocol=pickle.HIGHEST_PROTOCOL)
    except Exception as exc:
        raise FactoryExpansionError(
            f"Refreshable Factory '{key}' load() returned data that cannot be pickled "
            f"({type(exc).__name__}: {exc}); CLI worker processes receive each revision's "
            "data from the running application."
        ) from exc


def factory_key(factory: type) -> str:
    return f"{factory.__module__}.{factory.__qualname__}"


def validate_refreshable_routes(key: str, routes: Iterable[RouteSpec]) -> None:
    prefix = "a refreshable Factory serves"
    for route in sorted(routes, key=lambda item: item.id):
        subject = f"Refreshable Factory '{key}' route '{route.id}'"
        if is_websocket_route(route):
            raise FactoryExpansionError(
                f"{subject} is a WebSocket route; {prefix} HTTP endpoints only."
            )
        if route.autostart:
            raise FactoryExpansionError(
                f"{subject} declares autostart services; {prefix} endpoints only."
            )
        if route.watchers:
            raise FactoryExpansionError(
                f"{subject} declares file watchers; {prefix} endpoints only."
            )
        if dict(route.policies.get("idempotency") or {}).get("enabled"):
            raise FactoryExpansionError(f"{subject} enables idempotency; {prefix} endpoints only.")


@dataclass
class _FactoryRecord:
    factory: type
    key: str
    expansion_ctx: Any
    stacks: tuple[type, ...]
    fingerprint: str = ""
    revision: int = 1
    route_ids: frozenset[str] = frozenset()
    model_ids: frozenset[str] = frozenset()
    stack_ids: frozenset[str] = frozenset()
    data: Any = None
    payload: bytes = b""


@dataclass(frozen=True)
class _Prepared:
    record: _FactoryRecord
    expanded: Any
    data: Any
    payload: bytes
    stacks: tuple[type, ...]
    next_stacks: tuple[type, ...]
    addition: ConfigGraph
    graph: ConfigGraph
    change: FactoryRefreshChange
    interface_routes: dict[str, Any]
    interface_surfaces: dict[str, Any]
    contexts: dict[str, Any]
    managed: Any
    plugin_states: tuple[Any, ...]
    plugin_usages: tuple[Any, ...]
    swaps: dict[str, PreparedAdapterRefresh]


def _factory_graph(instance: Any, stacks: Sequence[type]) -> ConfigGraph:
    graph = ConfigGraph(defer_hash=True)
    for stack_cls in stacks:
        config_cls: Any = getattr(stack_cls, "_latest_subclass", None) or stack_cls
        config = config_cls.get_config(prefix=instance.prefix)
        for model_spec in config.models.values():
            graph.add_model(model_spec)
        for route_spec in config.routes:
            route_spec.application_id = None
            graph.add_route(route_spec)
        for stack_spec in config.stacks.values():
            graph.add_stack(stack_spec)
    graph.refresh_hash()
    return graph


class FactoryRefreshService:
    """Owns the revisions of an application's refreshable Factories.

    It also names the routes of every declared Factory, so endpoint selection can expand
    ``"<Factory>.*"``.
    """

    def __init__(
        self,
        instance: Any,
        records: Sequence[RefreshableFactory],
        factories: Sequence[ExpandedFactory] = (),
    ) -> None:
        self._instance = instance
        self._expanded = tuple(
            entry for entry in factories if not getattr(entry.factory, "refreshable", False)
        )
        self._plain: dict[str, FactoryRoutes] = {}
        self._records: dict[str, _FactoryRecord] = {}
        for entry in records:
            key = factory_key(entry.factory)
            self._records[key] = _FactoryRecord(
                factory=entry.factory,
                key=key,
                expansion_ctx=entry.expansion_ctx,
                stacks=tuple(entry.stacks),
                data=entry.data,
            )
        self._lock: asyncio.Lock | None = None
        self._lock_loop: asyncio.AbstractEventLoop | None = None

    @property
    def has_refreshable(self) -> bool:
        return bool(self._records)

    def initialize(self) -> None:
        for record in self._records.values():
            graph = _factory_graph(self._instance, record.stacks)
            validate_refreshable_routes(record.key, graph.iter_routes())
            record.fingerprint = graph.hash
            record.payload = _revision_payload(record.key, record.data)
            record.revision = 1
            record.route_ids = frozenset(route.id for route in graph.routes)
            record.model_ids = frozenset(graph.models)
            record.stack_ids = frozenset(graph.stacks)
        self._plain = self._plain_factory_routes()
        if not self.has_refreshable:
            return
        for output_name, adapter in self._instance.adapters.items():
            if type(adapter).prepare_refresh is Adapter.prepare_refresh:
                raise TypeError(
                    f"Adapter output '{output_name}' ({adapter.name}) does not implement "
                    "prepare_refresh; refreshable Factories require every adapter to support "
                    "Factory refresh."
                )

    def _record_for(self, factory: type) -> _FactoryRecord:
        for record in self._records.values():
            if record.factory is factory:
                return record
        raise ValueError(
            f"'{getattr(factory, '__qualname__', factory)}' is not a refreshable Factory of "
            f"application '{self._instance.name}'."
        )

    def revision(self, factory: type) -> FactoryRevision:
        record = self._record_for(factory)
        return FactoryRevision(record.key, record.revision, record.fingerprint)

    def revisions(self) -> dict[str, str]:
        return {key: record.fingerprint for key, record in self._records.items()}

    def snapshots(self) -> dict[str, FactoryRevisionSnapshot]:
        return {
            key: FactoryRevisionSnapshot(record.fingerprint, record.payload)
            for key, record in self._records.items()
        }

    def routes(
        self, replacing: Mapping[str, frozenset[str]] | None = None
    ) -> tuple[FactoryRoutes, ...]:
        """Name the routes of every declared Factory, ordered by Factory key.

        ``replacing`` gives the route ids of a refreshable Factory's prepared revision.
        """

        replaced = dict(replacing or {})
        refreshable = (
            FactoryRoutes(
                key=key,
                name=record.factory.__name__,
                refreshable=True,
                route_ids=replaced.get(key, record.route_ids),
            )
            for key, record in self._records.items()
        )
        return tuple(sorted((*self._plain.values(), *refreshable), key=lambda item: item.key))

    def _plain_factory_routes(self) -> dict[str, FactoryRoutes]:
        """Route ids of each plain Factory, from the Stack scopes it generated."""

        routes = tuple(self._instance.config.routes)
        plain: dict[str, FactoryRoutes] = {}
        for entry in self._expanded:
            key = factory_key(entry.factory)
            scopes = {
                str(scope)
                for scope in (getattr(stack, "_stack_scope_id", None) for stack in entry.stacks)
                if scope
            }
            route_ids = frozenset(
                route.id
                for route in routes
                if route.stack_scope_id and route.stack_scope_id in scopes
            )
            previous = plain.get(key)
            plain[key] = FactoryRoutes(
                key=key,
                name=entry.factory.__name__,
                refreshable=False,
                route_ids=route_ids | (previous.route_ids if previous else frozenset()),
            )
        return plain

    def owns_route(self, route_id: str) -> str | None:
        for key, record in self._records.items():
            if route_id in record.route_ids:
                return key
        return None

    def _lock_for_running_loop(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock is None or self._lock_loop is not loop:
            self._lock = asyncio.Lock()
            self._lock_loop = loop
        return self._lock

    async def refresh(self, factory: type) -> FactoryRefreshReceipt:
        worker = current_worker()
        if worker is not None and worker.kind == "pool":
            raise UnavailableInWorkerError(
                "A Factory refresh runs only in the main process. "
                "Remove the endpoint from workers.py."
            )
        record = self._record_for(factory)
        async with self._lock_for_running_loop():
            prepared = self._prepare(record)
            if prepared is None:
                return FactoryRefreshReceipt(
                    factory=record.key,
                    revision=record.revision,
                    fingerprint=record.fingerprint,
                    changed=False,
                    added=(),
                    removed=(),
                    updated=(),
                )
            self._commit(prepared)
            await self._announce(prepared)
            change = prepared.change
            return FactoryRefreshReceipt(
                factory=record.key,
                revision=change.revision,
                fingerprint=change.fingerprint,
                changed=True,
                added=change.added,
                removed=change.removed,
                updated=change.updated,
            )

    def synchronize(self, snapshots: Mapping[str, FactoryRevisionSnapshot]) -> None:
        current = self.revisions()
        if set(snapshots) != set(current):
            raise FactoryRevisionMismatch(
                factory=sorted(set(snapshots) ^ set(current))[0], reason=_DIFFERENT_FACTORIES
            )
        for key, snapshot in sorted(snapshots.items()):
            record = self._records[key]
            if record.fingerprint == snapshot.fingerprint:
                continue
            if snapshot.data is None:
                raise FactoryRevisionMismatch(factory=key, reason=_NO_REVISION_DATA)
            asyncio.run(self._adopt(record, snapshot))

    async def _adopt(self, record: _FactoryRecord, snapshot: FactoryRevisionSnapshot) -> None:
        """Bring one Factory to the revision a running application reported, from its data."""
        assert snapshot.data is not None
        async with self._lock_for_running_loop():
            try:
                value = pickle.loads(snapshot.data)
            except Exception as exc:
                raise FactoryRefreshFailed(
                    factory=record.key,
                    previous_revision=record.revision,
                    previous_fingerprint=record.fingerprint,
                    reason=f"{type(exc).__name__}: {exc}",
                ) from exc
            prepared = self._prepare(record, FactoryData(value))
            actual = record.fingerprint if prepared is None else prepared.change.fingerprint
            if actual != snapshot.fingerprint:
                if prepared is not None:
                    for swap in prepared.swaps.values():
                        swap.discard()
                raise FactoryRevisionMismatch(
                    factory=record.key,
                    reason=(
                        f"its revision data expands to fingerprint {actual}, not "
                        f"{snapshot.fingerprint}; the generated surfaces depend on state "
                        "outside load()."
                    ),
                )
            assert prepared is not None
            self._commit(prepared)
            await self._announce(prepared)

    def _prepare(
        self, record: _FactoryRecord, supplied: FactoryData | None = None
    ) -> _Prepared | None:
        instance = self._instance
        swaps: dict[str, PreparedAdapterRefresh] = {}
        try:
            expanded = expand_factories(
                (record.factory,),
                ctx=record.expansion_ctx,
                artefact_catalog=ArtefactCatalog(),
                supplied=None if supplied is None else {record.factory: supplied.value},
            )
            data = expanded.data[record.factory]
            stacks = tuple(instance._prepare_stack(stack) for stack in expanded.stacks)
            scoped = instance._plugin_manager.default_policies_by_scope(instance)
            for stack in stacks:
                stack._stack_policy_defaults = dict(scoped.get(str(stack._stack_scope_id), {}))
                stack._config_cache = None
            addition = _factory_graph(instance, stacks)
            if addition.hash == record.fingerprint:
                return None
            payload = _revision_payload(record.key, data)
            validate_refreshable_routes(record.key, addition.iter_routes())
            graph = instance.config.replacing(
                removed_route_ids=record.route_ids,
                removed_model_ids=record.model_ids,
                removed_stack_ids=record.stack_ids,
                addition=addition,
            )
            routes, interface_routes, interface_surfaces = resolve_graph_interfaces(instance, graph)
            new_ids = frozenset(route.id for route in addition.routes)
            old_by_id = {
                route.id: route for route in instance.config.routes if route.id in record.route_ids
            }
            added = sorted(new_ids - record.route_ids)
            removed = sorted(record.route_ids - new_ids)
            updated = sorted(
                route_id
                for route_id in new_ids & record.route_ids
                if addition.get_route_by_id(route_id).to_dict()  # type: ignore[union-attr]
                != old_by_id[route_id].to_dict()
            )
            change = FactoryRefreshChange(
                factory=record.key,
                revision=record.revision + 1,
                fingerprint=addition.hash,
                config=graph,
                routes=routes,
                factory_route_ids=new_ids,
                previous_factory_route_ids=record.route_ids,
                added=tuple(added),
                removed=tuple(removed),
                updated=tuple(updated),
            )
            factories = self.routes(replacing={record.key: new_ids})
            validate_route_permissions(graph, instance.access)
            vectors = extract_vector_metadata(
                graph,
                backend=getattr(instance, "vector_backend", None),
                backend_configs=getattr(instance, "vector_backend_configs", None),
                embeddings=getattr(instance, "embedding_runtime", None),
            )
            contexts = {
                name: dataclasses.replace(
                    output.context,
                    config=graph,
                    routes=routes,
                    interface_routes=dict(interface_routes),
                    interface_surfaces=dict(interface_surfaces),
                    vectors=vectors,
                    factories=factories,
                )
                for name, output in instance.outputs.items()
            }
            next_stacks = tuple(s for s in instance._stacks if s not in record.stacks) + stacks
            managed = instance._managed_execution.prepare_indexes(stacks=next_stacks, config=graph)
            old_scope_ids = {str(getattr(stack, "_stack_scope_id")) for stack in record.stacks}
            inherited_disabled = inherited_disabled_plugins(instance)
            plugin_states = [
                state for state in instance.plugin_states if state.scope.id not in old_scope_ids
            ]
            plugin_usages = [
                usage
                for usage in getattr(instance, "_plugin_selection_usages", ())
                if getattr(usage, "scope", None) not in old_scope_ids
            ]
            for stack in stacks:
                states, _entries, usages = stack_plugin_states(instance, stack, inherited_disabled)
                plugin_states.extend(
                    dataclasses.replace(state, status="ready")
                    if state.status == "selected"
                    else state
                    for state in states
                )
                plugin_usages.extend(usages)
            for name in instance.outputs:
                swaps[name] = instance.adapters[name].prepare_refresh(contexts[name], change)
        except Exception as exc:
            for swap in swaps.values():
                swap.discard()
            raise FactoryRefreshFailed(
                factory=record.key,
                previous_revision=record.revision,
                previous_fingerprint=record.fingerprint,
                reason=f"{type(exc).__name__}: {exc}",
            ) from exc
        return _Prepared(
            record=record,
            expanded=expanded,
            data=data,
            payload=payload,
            stacks=stacks,
            next_stacks=next_stacks,
            addition=addition,
            graph=graph,
            change=change,
            interface_routes=dict(interface_routes),
            interface_surfaces=dict(interface_surfaces),
            contexts=contexts,
            managed=managed,
            plugin_states=tuple(plugin_states),
            plugin_usages=tuple(plugin_usages),
            swaps=swaps,
        )

    def _commit(self, prepared: _Prepared) -> None:
        """Publish a prepared revision. Synchronous and free of I/O."""
        instance = self._instance
        record = prepared.record
        for stack in record.stacks:
            instance._artefact_catalog.discard(stack)
        instance._artefact_catalog.merge_from(prepared.expanded.artefact_catalog)
        instance._stacks[:] = list(prepared.next_stacks)
        instance._factory_manifest[:] = [
            entry
            for entry in instance._factory_manifest
            if not (entry.get("factory") == record.factory.__name__ and "application" not in entry)
        ] + list(prepared.expanded.manifest)
        instance.plugin_states = prepared.plugin_states
        instance._plugin_selection_usages = prepared.plugin_usages
        if getattr(instance, "runtime_state", None) is not None:
            instance.runtime_state.plugin_states = prepared.plugin_states
        instance.config = prepared.graph
        instance._executor.replace_config(prepared.graph)
        instance._executor.forget_routes(prepared.change.touched)
        instance._managed_execution.install_indexes(prepared.managed)
        instance.interface_routes = prepared.interface_routes
        instance.interface_surfaces_resolved = prepared.interface_surfaces
        for name, context in prepared.contexts.items():
            instance.adapter_contexts[name] = context
            instance.outputs[name] = dataclasses.replace(instance.outputs[name], context=context)
        for swap in prepared.swaps.values():
            swap.commit()
        record.stacks = prepared.stacks
        record.data = prepared.data
        record.payload = prepared.payload
        record.fingerprint = prepared.change.fingerprint
        record.revision = prepared.change.revision
        record.route_ids = prepared.change.factory_route_ids
        record.model_ids = frozenset(prepared.addition.models)
        record.stack_ids = frozenset(prepared.addition.stacks)
        instance.workers.rebind()

    async def _announce(self, prepared: _Prepared) -> None:
        for swap in prepared.swaps.values():
            try:
                await swap.announce()
            except Exception:
                logger.warning(
                    "Factory '%s' adapter announce failed", prepared.record.key, exc_info=True
                )
        if current_worker() is not None:
            return
        try:
            from stackemic.runtime.internal.devtools import refresh_runtime_artifacts

            refresh_runtime_artifacts(self._instance)
        except Exception:
            logger.warning(
                "Factory '%s' runtime artifact refresh failed", prepared.record.key, exc_info=True
            )


__all__ = [
    "FactoryRefreshFailed",
    "FactoryRefreshReceipt",
    "FactoryRefreshService",
    "FactoryRevision",
    "FactoryRevisionMismatch",
    "FactoryRevisionSnapshot",
    "factory_key",
    "validate_refreshable_routes",
]
