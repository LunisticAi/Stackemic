"""Stack surface registration."""

from __future__ import annotations

from typing import Dict, List, Tuple, Type


class StackSurfaceRegistrar:
    """Owns stack-local surface registration by model signature."""

    def __init__(self) -> None:
        self._surfaces: Dict[Tuple[str, ...], List[Type]] = {}

    def register(self, signature: Tuple[str, ...], surface_class: Type) -> None:
        if not isinstance(surface_class, type):
            return
        if not isinstance(signature, tuple) or not signature:
            return

        route_base = str(getattr(surface_class, "__route__", "") or "").strip()
        if not route_base:
            return

        if not self._has_endpoint_methods(surface_class):
            return

        normalized_signature = tuple(sorted(str(item) for item in signature if str(item)))
        existing = self._surfaces.setdefault(normalized_signature, [])
        if surface_class not in existing:
            existing.append(surface_class)

    def get_surfaces(self, signature: Tuple[str, ...]) -> List[Type]:
        if not isinstance(signature, tuple) or not signature:
            return []
        requested = set(str(item) for item in signature if str(item))
        if not requested:
            return []

        collected: List[Type] = []
        seen: set[Type] = set()
        for registered_signature, surfaces in self._surfaces.items():
            registered = set(str(item) for item in registered_signature if str(item))
            if not requested.issubset(registered):
                continue
            for surface in surfaces:
                if surface in seen:
                    continue
                seen.add(surface)
                collected.append(surface)
        return collected

    def get_stack_as_tables(self) -> List[Type]:
        collected: List[Type] = []
        seen: set[Type] = set()
        for surfaces in self._surfaces.values():
            for surface in surfaces:
                if not isinstance(surface, type):
                    continue
                if surface in seen:
                    continue
                seen.add(surface)
                collected.append(surface)
        return collected

    def _has_endpoint_methods(self, surface_class: Type) -> bool:
        if hasattr(surface_class, "get_http_methods") and callable(surface_class.get_http_methods):
            try:
                if bool(surface_class.get_http_methods() or {}):
                    return True
            except Exception:
                return False

        for name in dir(surface_class):
            candidate = getattr(surface_class, name, None)
            if callable(candidate) and hasattr(candidate, "_http_metadata"):
                return True
        return False


surface_registrar = StackSurfaceRegistrar()


def register(signature: Tuple[str, ...], surface_class: Type) -> None:
    surface_registrar.register(signature, surface_class)


def get_surfaces(signature: Tuple[str, ...]) -> List[Type]:
    return surface_registrar.get_surfaces(signature)


def get_stack_as_tables() -> List[Type]:
    return surface_registrar.get_stack_as_tables()


def get_registered_stacks() -> List[Type]:
    return []
