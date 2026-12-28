from __future__ import annotations

from dataclasses import dataclass
from importlib import metadata
from typing import Any, Sequence

from stackemic.core.contracts.class_arguments import object_from_class
from stackemic.packaging.distributions import (
    ensure_component_distribution_compatible,
    ensure_entry_point_distribution_compatible,
)
from stackemic.packaging.entry_points import (
    ADAPTERS_ENTRY_POINT_GROUP,
    DEFAULT_ADAPTERS_ENTRY_POINT_GROUP,
)
from stackemic.vectors.provider import VectorBackendProvider, is_vector_backend_provider

from .adapter import Adapter
from .clients import ClientsAdapter
from .runtime_asgi import RuntimeASGIAdapter


@dataclass(frozen=True)
class ResolvedAdapterOutputs:
    adapters: dict[str, Adapter]
    primary_adapter_name: str


def resolve_adapter(adapter: str | Adapter | None) -> Adapter:
    candidate = _resolve_adapter_candidate(adapter)
    if is_vector_backend_provider(candidate):
        raise TypeError(
            "Vector backends are not transport adapters; pass it as Stackemic(..., vectors=...)."
        )
    if not isinstance(candidate, Adapter):
        raise TypeError("Adapter must be an instance of the SDK Adapter base class.")
    _validate_adapter_output_contract(candidate)
    return candidate


def _resolve_adapter_candidate(adapter: str | Adapter | VectorBackendProvider | None) -> Any:
    if adapter is None:
        return _load_default_adapter()

    if isinstance(adapter, str):
        matches = [
            entry_point
            for entry_point in _iter_adapter_entry_points()
            if entry_point.name == adapter
        ]
        if len(matches) > 1:
            raise ImportError(f"Multiple adapters are registered as '{adapter}'.")
        if matches:
            entry_point = matches[0]
            resolved = _load_entry_point(entry_point, ADAPTERS_ENTRY_POINT_GROUP)
            candidate = resolved() if isinstance(resolved, type) else resolved
            ensure_component_distribution_compatible(candidate)
            return candidate
        raise ImportError(f"Unknown adapter '{adapter}'.")

    if is_vector_backend_provider(adapter):
        raise TypeError(
            "Vector backends are not transport adapters; pass it as Stackemic(..., vectors=...)."
        )

    adapter = object_from_class(adapter, option="adapters", base=Adapter)
    if isinstance(adapter, Adapter):
        ensure_component_distribution_compatible(adapter)
        return adapter

    raise TypeError("Adapter must be an instance of the SDK Adapter base class.")


def resolve_adapter_outputs(
    adapters: Sequence[Any] | None,
) -> ResolvedAdapterOutputs:
    if adapters is None:
        resolved_sequence = [resolve_adapter(None)]
    else:
        if isinstance(adapters, (str, bytes)) or not isinstance(adapters, Sequence):
            raise TypeError("Stackemic(..., adapters=...) must be a list of adapter specs.")
        adapter_specs = list(adapters)
        if not adapter_specs:
            raise ValueError(
                "Stackemic(..., adapters=[]) must not be empty; omit adapters to discover the default."
            )
        resolved_sequence = []
        for adapter in adapter_specs:
            if adapter is None:
                raise TypeError(
                    "None is only valid as the adapters argument; explicit adapter lists must contain adapter specs."
                )
            candidate = _resolve_adapter_candidate(adapter)
            if not isinstance(candidate, Adapter):
                raise TypeError("Adapter must be an instance of the SDK Adapter base class.")
            _validate_adapter_output_contract(candidate)
            resolved_sequence.append(candidate)

    for adapter in resolved_sequence:
        if not isinstance(adapter, Adapter):
            raise TypeError("Adapter must be an instance of the SDK Adapter base class.")
        _validate_adapter_output_contract(adapter)

    asgi_outputs = [
        adapter for adapter in resolved_sequence if getattr(adapter, "output_kind", None) == "asgi"
    ]
    if len(asgi_outputs) > 1:
        raise TypeError(
            "Only one ASGI adapter is supported; pass one ASGI adapter plus non-ASGI server adapters."
        )
    if not asgi_outputs:
        if adapters is None:
            raise TypeError("The default adapter output must be ASGI-callable.")
        primary_adapter = RuntimeASGIAdapter()
        resolved_sequence.insert(0, primary_adapter)
        asgi_outputs = [primary_adapter]

    if any(str(getattr(adapter, "name", "")).strip() == "clients" for adapter in resolved_sequence):
        raise TypeError("Adapter name 'clients' is reserved for generated clients.")
    resolved_sequence.append(ClientsAdapter())

    resolved_adapters: dict[str, Adapter] = {}
    seen_names: set[str] = set()
    for adapter in resolved_sequence:
        adapter_name = str(getattr(adapter, "name", "")).strip()
        if not adapter_name:
            raise TypeError("Adapter name must be a non-empty string.")
        if adapter_name in seen_names:
            raise TypeError(
                f"Duplicate adapter name '{adapter_name}' in Stackemic(..., adapters=[...])."
            )
        seen_names.add(adapter_name)
        resolved_adapters[adapter_name] = adapter

    primary_adapter_name = str(asgi_outputs[0].name).strip()
    return ResolvedAdapterOutputs(
        adapters=resolved_adapters,
        primary_adapter_name=primary_adapter_name,
    )


def _validate_adapter_output_contract(adapter: Any) -> None:
    if getattr(adapter, "output_kind", None) not in {"asgi", "server", "mount", "client"}:
        raise TypeError("Adapter output_kind must be 'asgi', 'server', 'mount', or 'client'.")


def _iter_adapter_entry_points() -> Any:
    return _iter_entry_points(ADAPTERS_ENTRY_POINT_GROUP)


def _iter_default_adapter_entry_points() -> Any:
    return _iter_entry_points(DEFAULT_ADAPTERS_ENTRY_POINT_GROUP)


def _iter_entry_points(group: str) -> Any:
    try:
        return metadata.entry_points(group=group)
    except Exception as exc:
        raise RuntimeError(f"Failed to enumerate entry-point group '{group}': {exc}") from exc


def _load_entry_point(entry_point: Any, group: str) -> Any:
    name = str(getattr(entry_point, "name", "<unnamed>") or "<unnamed>")
    ensure_entry_point_distribution_compatible(entry_point)
    try:
        return entry_point.load()
    except Exception as exc:
        raise ImportError(
            f"Failed to load entry point '{name}' from group '{group}': {exc}"
        ) from exc


def _load_default_adapter() -> Adapter:
    entry_points = list(_iter_default_adapter_entry_points())
    if len(entry_points) > 1:
        raise ImportError("Multiple default Stackemic adapters are installed.")
    if entry_points:
        entry_point = entry_points[0]
        resolved = _load_entry_point(entry_point, DEFAULT_ADAPTERS_ENTRY_POINT_GROUP)
        candidate = resolved() if isinstance(resolved, type) else resolved
        if not isinstance(candidate, Adapter):
            raise TypeError(
                f"Default adapter entry point '{entry_point.name}' did not return an Adapter."
            )
        ensure_component_distribution_compatible(candidate)
        return candidate
    raise ImportError(
        "No default ASGI adapter is installed. Install an adapter package that "
        f"publishes {DEFAULT_ADAPTERS_ENTRY_POINT_GROUP} or pass adapters=[...] with "
        "exactly one ASGI adapter."
    )
