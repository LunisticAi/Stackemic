from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import Any, ClassVar

from .context import AdapterContext
from .output import AdapterBuildResult, AdapterOutput, AdapterOutputKind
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

    def server_names(self, output: AdapterOutput) -> tuple[str, ...]:
        """The named servers of ``output`` that the host of a merged application can serve."""
        del output
        return ()

    def serve_merged(
        self,
        output: AdapterOutput,
        source: AdapterOutput,
        *,
        application: str,
        names: Mapping[str, str],
    ) -> None:
        """Serve servers of the merged ``application`` from ``output``, the output of the host.

        ``source`` is the output of the application. ``names`` gives each server its public name.
        """
        del output, source, application, names
        raise NotImplementedError(f"Adapter {self.name!r} does not serve merged applications.")
