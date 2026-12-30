"""The view that the MCP server of a merged application has of the graph of its host.

A merged application declares its servers against its own graph. The host publishes the same
routes under other names, paths and ids, so the host resolves the declaration through this view.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any


def _route_key(route: Any) -> tuple[str, str, str]:
    """What identifies a route in the child and in the host: neither its name nor its path."""

    return (str(route.owner_model_id), str(route.method_name), str(route.http_method).upper())


@dataclass(frozen=True)
class MergedApplicationView:
    """The routes of one merged application, with the class names of that application."""

    application: str
    source: Any  # The adapter context of the merged application

    def _route_ids(self, ctx: Any) -> dict[str, str]:
        published = {_route_key(route): str(route.id) for route in ctx.routes}
        return {
            str(route.id): published[_route_key(route)]
            for route in self.source.routes
            if _route_key(route) in published
        }

    def context(self, ctx: Any) -> Any:
        """The context of the host, limited to this application and named as it names itself."""

        own = {_route_key(route): route for route in self.source.routes}
        renamed = [
            (route, own[_route_key(route)]) for route in ctx.routes if _route_key(route) in own
        ]
        routes = tuple(
            replace(
                route,
                owner=source.owner,
                stack_name=source.stack_name,
                name_prefix=source.name_prefix,
            )
            for route, source in renamed
        )
        names = {route.owner: source.owner for route, source in renamed}
        config = copy.copy(ctx.config)
        config.stacks = dict(self.source.config.stacks)
        ids = self._route_ids(ctx)
        return replace(
            ctx,
            routes=routes,
            config=config,
            factories=tuple(
                replace(
                    factory,
                    route_ids=frozenset(ids[item] for item in factory.route_ids if item in ids),
                )
                for factory in self.source.factories
            ),
            vectors=tuple(
                replace(vector, model_name=names[vector.model_name])
                for vector in ctx.vectors
                if vector.model_name in names
            ),
        )

    def selection(self, selection: Any, ctx: Any) -> Any:
        """Translate the exact route ids of an authored selection to the ids of the host."""

        ids = self._route_ids(ctx)

        def translate(value: Any) -> Any:
            if isinstance(value, str):
                return ids.get(value, value)
            if isinstance(value, Mapping):
                return {translate(key): options for key, options in value.items()}
            if isinstance(value, (list, tuple)):
                return [translate(item) for item in value]
            return value

        return translate(selection)


__all__ = ["MergedApplicationView"]
