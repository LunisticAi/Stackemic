"""CLI runtime composition."""

from __future__ import annotations

from typing import Any

from stackemic.adapters.sdk import AdapterBuildResult, AdapterSurface, application_lifespan_for

from ..documentation import create_documentation
from ..projection.mapping import CliRouteMapping
from .bundle import CliBundle
from .entrypoints import TyperEntrypointRegistry
from .typer_app import build_typer_app


def build_cli_runtime(
    ctx: Any,
    app_name: str,
    mappings: tuple[CliRouteMapping, ...],
) -> AdapterBuildResult:
    """Build CLI bundle, Typer app, runtime export, and adapter surface."""

    commands = ()
    typer_app_name = app_name
    bundle = CliBundle(
        app_name=app_name,
        typer_app_name=typer_app_name,
        routes=ctx.routes,
        mappings=mappings,
        application_native_commands={typer_app_name: commands},
        typer_app=build_typer_app(
            mappings,
            ctx,
            native_commands=commands,
            typer_app_name=typer_app_name,
        ),
        executor=ctx.executor,
        ctx=ctx,
        application_lifespan=application_lifespan_for(
            getattr(getattr(ctx, "bindings", None), "owner_app", None)
        ),
    )
    entrypoints = TyperEntrypointRegistry(ctx, bundle)
    return AdapterBuildResult(
        target=bundle,
        documentation=create_documentation(ctx, bundle),
        runtime_exports={"cli": bundle, "typer": entrypoints},
        surfaces=(
            AdapterSurface(
                target=bundle.typer_app,
                kind="server",
                metadata={
                    "app_name": app_name,
                    "typer_app_name": typer_app_name,
                },
            ),
        ),
    )


__all__ = ["TyperEntrypointRegistry", "build_cli_runtime"]
