"""Application-bound Typer entrypoint definitions."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal

from stackemic.adapters.sdk import (
    AdapterLauncher,
    AdapterProjection,
    AdapterRouteExposure,
    CliEndpointFields,
    CommonEndpointFields,
    EndpointSelection,
    FactoryRefreshChange,
    PreparedAdapterRefresh,
    adapter_documentation_id,
    adapter_publication_transaction,
    register_adapter_application,
    resolve_endpoint_access,
    resolve_endpoint_definitions,
)

from ..command import compile_local_commands
from ..projection.mapping import CliRouteMapping, map_endpoint_definitions
from ..projection.options import CLI_EXTENSION_FIELDS, validate_run_in
from .bundle import CliBundle
from .refresh import BuiltApplication, TyperRefresh
from .typer_app import build_typer_app


@dataclass(frozen=True)
class _ApplicationDefinition:
    """The authored inputs of one Typer application, kept so a Factory refresh can rebuild it."""

    endpoints: Any
    common: Any
    extend: Any
    access: str
    run_in: str
    command_name: str | None
    local_commands: tuple[Any, ...]
    options: Mapping[str, Any]


class TyperEntrypointRegistry:
    """Mutable registry for application-bound Typer applications."""

    def __init__(self, ctx: Any, bundle: CliBundle) -> None:
        self._ctx = ctx
        self._bundle = bundle
        self._default_name = bundle.typer_app_name
        self._authored_applications: set[str] = set()
        self._definitions: dict[str, _ApplicationDefinition] = {}
        self._applications: dict[str, Any] = {self._default_name: bundle.typer_app}
        bundle.applications[self._default_name] = bundle.typer_app
        bundle.application_mappings[self._default_name] = tuple(bundle.mappings)

    def names(self) -> tuple[str, ...]:
        return tuple(self._applications)

    def application(
        self,
        name: str | None = None,
        endpoints: EndpointSelection[CliEndpointFields] | None = None,
        *,
        access: str = "inherit",
        run_in: Literal["worker", "service"] = "worker",
        common: Mapping[str, CommonEndpointFields] | None = None,
        extend: Mapping[str, CliEndpointFields] | None = None,
        command_name: str | None = None,
        commands: Any = None,
        **options: Any,
    ) -> Any:
        owner_app = getattr(getattr(self._ctx, "bindings", None), "owner_app", None)
        runtime_state = getattr(owner_app, "runtime_state", None)
        if getattr(runtime_state, "lifespan_active", False):
            raise RuntimeError(
                "Typer application definitions must be completed before serving starts."
            )
        default_name = self._default_name
        app_name = default_name if name is None else str(name).strip()
        if not app_name:
            raise ValueError("Typer application name must not be empty.")
        values = dict(options)
        if command_name is not None:
            if (
                not isinstance(command_name, str)
                or re.fullmatch(r"[a-z0-9][a-z0-9-]*", command_name) is None
            ):
                raise ValueError("Typer command_name must be a non-empty shell-safe name.")
            values["name"] = command_name
        if "stacks" in values:
            raise TypeError("Typer application stacks input is removed; use endpoints='<Stack>.*'.")
        if "managed_output" in values:
            raise ValueError(
                "Typer application option 'managed_output' is framework-owned and cannot be replaced."
            )
        values.setdefault("managed_output", True)
        resolve_endpoint_access(access, route=None, interface="cli", surface_name=app_name)
        validate_run_in(run_in, f"Typer application {app_name!r}")
        definition = _ApplicationDefinition(
            endpoints=endpoints,
            common=common,
            extend=extend,
            access=access,
            run_in=run_in,
            command_name=command_name,
            local_commands=compile_local_commands(commands),
            options=values,
        )
        mappings, invokable = self._resolve_mappings(self._ctx, app_name, definition)
        local_commands = definition.local_commands
        if app_name in self._applications:
            if app_name in self._authored_applications:
                raise ValueError(f"Typer application '{app_name}' is already defined.")
            if app_name != default_name:
                return self._applications[app_name]
        app = self._build_typer(self._ctx, app_name, definition, invokable)
        # The application and all staged values are complete; publish the
        # registry assignment and owner state as one transaction.
        previous_mappings = self._bundle.mappings
        previous_typer_app = self._bundle.typer_app
        previous_applications = dict(self._applications)
        previous_bundle_applications = dict(self._bundle.applications)
        previous_application_mappings = dict(self._bundle.application_mappings)
        previous_native_commands = dict(self._bundle.application_native_commands)
        previous_default_declared = self._bundle.default_declared
        owner = getattr(getattr(self._ctx, "bindings", None), "owner_app", None)
        with adapter_publication_transaction(owner):
            try:
                if app_name == default_name:
                    self._bundle.mappings = tuple(mappings)
                    self._bundle.typer_app = app
                    self._bundle.default_declared = True
                self._applications[app_name] = app
                self._bundle.applications[app_name] = app
                self._bundle.application_mappings[app_name] = tuple(mappings)
                self._bundle.application_native_commands[app_name] = local_commands
                self._authored_applications.add(app_name)
                self._definitions[app_name] = definition
                self._publish_projection(app_name, tuple(mappings))
                self._register_application(app_name, app)
            except BaseException:
                self._bundle.mappings = previous_mappings
                self._bundle.typer_app = previous_typer_app
                self._bundle.default_declared = previous_default_declared
                self._applications.clear()
                self._applications.update(previous_applications)
                self._bundle.applications.clear()
                self._bundle.applications.update(previous_bundle_applications)
                self._bundle.application_mappings.clear()
                self._bundle.application_mappings.update(previous_application_mappings)
                self._bundle.application_native_commands.clear()
                self._bundle.application_native_commands.update(previous_native_commands)
                self._authored_applications.discard(app_name)
                self._definitions.pop(app_name, None)
                raise
        return app

    @staticmethod
    def _resolve_mappings(
        ctx: Any, name: str, definition: _ApplicationDefinition
    ) -> tuple[tuple[CliRouteMapping, ...], tuple[CliRouteMapping, ...]]:
        """Resolve one application's endpoint selection to its mappings and invokable subset."""
        resolved = resolve_endpoint_definitions(
            ctx,
            definition.endpoints,
            common=definition.common,
            extend=definition.extend,
            access=definition.access,
            interface="cli",
            surface_name=name,
            extension_fields=CLI_EXTENSION_FIELDS,
        )
        mappings = tuple(
            map_endpoint_definitions(
                resolved, access=definition.access, surface_name=name, run_in=definition.run_in
            )
        )
        return mappings, tuple(mapping for mapping in mappings if mapping.enabled)

    @staticmethod
    def _build_typer(
        ctx: Any,
        name: str,
        definition: _ApplicationDefinition,
        invokable: tuple[CliRouteMapping, ...],
    ) -> Any:
        return build_typer_app(
            invokable,
            ctx,
            native_commands=definition.local_commands,
            typer_app_name=name,
            native_options=dict(definition.options),
        )

    def _build_application(
        self, ctx: Any, name: str, definition: _ApplicationDefinition
    ) -> BuiltApplication:
        mappings, invokable = self._resolve_mappings(ctx, name, definition)
        return BuiltApplication(
            app=self._build_typer(ctx, name, definition, invokable),
            mappings=mappings,
            invokable=invokable,
            native_commands=definition.local_commands,
        )

    def prepare_refresh(self, ctx: Any, change: FactoryRefreshChange) -> PreparedAdapterRefresh:
        """Rebuild every authored application against the new graph without publishing it."""
        built = {
            name: self._build_application(ctx, name, definition)
            for name, definition in self._definitions.items()
        }
        rows = {
            name: self._projection_rows(name, application.mappings)
            for name, application in built.items()
        }
        return TyperRefresh(self, ctx, built, rows)

    def _register_application(self, application_name: str, app: Any) -> None:
        instance = getattr(getattr(self._ctx, "bindings", None), "owner_app", None)
        if instance is None:
            return
        output_name = str(getattr(self._ctx, "output_name", "cli"))
        output = getattr(instance, "outputs", {}).get(output_name)
        if output is None:
            raise ValueError(
                f"Adapter output '{output_name}' is not registered for CLI publication."
            )
        register_adapter_application(
            owner=instance,
            output_name=output_name,
            adapter_name=str(getattr(self._ctx, "adapter_name", "cli")),
            interface_name="cli",
            surface_name=application_name,
            target=app,
            launcher=AdapterLauncher(kind="typer", options={"application": application_name}),
            projection=output.projection,
            metadata={"application": application_name},
        )

    def _publish_projection(
        self, application_name: str, mappings: tuple[CliRouteMapping, ...]
    ) -> None:
        instance = getattr(getattr(self._ctx, "bindings", None), "owner_app", None)
        if instance is None:
            return
        output = getattr(instance, "outputs", {}).get(getattr(self._ctx, "output_name", "cli"))
        if output is None:
            raise ValueError(
                f"Adapter output '{self._ctx.output_name}' is not registered for CLI publication."
            )
        self._install_projection_rows(
            application_name, self._projection_rows(application_name, mappings)
        )

    def _projection_rows(
        self, application_name: str, mappings: tuple[CliRouteMapping, ...]
    ) -> tuple[AdapterRouteExposure, ...]:
        """The route exposure rows that describe one application's commands."""
        output_name = str(getattr(self._ctx, "output_name", "cli"))
        adapter_name = str(getattr(self._ctx, "adapter_name", "cli"))
        return tuple(
            AdapterRouteExposure(
                route_id=str(getattr(mapping.route_spec, "id", "") or ""),
                output_name=output_name,
                adapter_name=adapter_name,
                surface_name=application_name,
                transport="server",
                visible=bool(getattr(mapping, "enabled", True)),
                kind="command",
                name=" ".join(mapping.command),
                tags=tuple(mapping.tags),
                description=mapping.description,
                metadata={
                    "application": application_name,
                    **(
                        {
                            "documentation_entity_id": adapter_documentation_id(
                                output_name,
                                application_name,
                                "cli.command",
                                adapter_documentation_id(*mapping.command),
                            )
                        }
                        if mapping.enabled
                        else {}
                    ),
                },
            )
            for mapping in mappings
        )

    def _install_projection_rows(
        self, application_name: str, rows: tuple[AdapterRouteExposure, ...]
    ) -> None:
        """Replace the rows of one application in the output projection."""
        instance = getattr(getattr(self._ctx, "bindings", None), "owner_app", None)
        outputs = getattr(instance, "outputs", {})
        output_name = str(getattr(self._ctx, "output_name", "cli"))
        output = outputs[output_name]
        outputs[output_name] = replace(
            output,
            projection=AdapterProjection(
                routes=tuple(
                    row
                    for row in output.projection.routes
                    if row.metadata.get("application") != application_name
                )
                + rows,
            ),
        )


__all__ = ["TyperEntrypointRegistry"]
