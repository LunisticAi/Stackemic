from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from .context import AdapterContext
from .output import AdapterBuildResult, AdapterOutputKind
from .refresh import FactoryRefreshChange, PreparedAdapterRefresh


class Adapter(ABC):
    """Nominal contract for transport adapters."""

    name: ClassVar[str]
    output_kind: ClassVar[AdapterOutputKind]
    interface_name: ClassVar[str | None] = None

    @abstractmethod
    def build(self, ctx: AdapterContext) -> AdapterBuildResult: ...

    def prepare_response(self, result: Any) -> Any | None:
        del result
        return None

    def prepare_refresh(
        self, ctx: AdapterContext, change: FactoryRefreshChange
    ) -> PreparedAdapterRefresh:
        """Build this adapter's replacement for one Factory revision without publishing it."""
        del ctx, change
        raise NotImplementedError(f"Adapter {self.name!r} does not support Factory refresh.")
