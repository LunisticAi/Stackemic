"""Starlette adapter topology projection."""

from __future__ import annotations

from stackemic.adapters.sdk import AdapterContext, AdapterProjection, build_http_projection


def build_projection(ctx: AdapterContext) -> AdapterProjection:
    """Build Starlette's shared HTTP projection."""

    return build_http_projection(ctx)


__all__ = ["build_projection"]
