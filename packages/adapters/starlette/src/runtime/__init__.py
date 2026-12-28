"""Starlette runtime construction."""

from __future__ import annotations

from typing import TYPE_CHECKING

from stackemic.adapters.sdk import CONTEXT_ATTRIBUTE, AdapterContext

from ..response import adapt_response
from .routes import build_routes

if TYPE_CHECKING:
    from starlette.applications import Starlette as StarletteApp

try:
    from starlette.applications import Starlette
except ImportError:  # pragma: no cover
    Starlette = None  # type: ignore


def build_runtime(ctx: AdapterContext) -> StarletteApp:
    """Build the Starlette application for one adapter context."""

    if Starlette is None:
        raise ImportError("Starlette is required to build a Starlette adapter app.")

    app = Starlette(routes=build_routes(ctx), lifespan=ctx.lifespan)
    setattr(app, "_stackemic_runtime_to_starlette_response", adapt_response)
    setattr(app, CONTEXT_ATTRIBUTE, ctx)
    return app


__all__ = ["build_runtime"]
