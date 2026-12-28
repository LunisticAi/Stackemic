"""Typer application construction."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime, time
from enum import Enum
from functools import cache
from pathlib import Path
from types import UnionType
from typing import Any, Literal, Union, cast, get_args, get_origin
from uuid import UUID, uuid4

from stackemic.adapters.sdk import (
    ApplicationInvocationContext,
    EndpointBindingError,
    bind_endpoint_arguments,
    refuse_required_uploads,
    render_endpoint_help,
    resolve_endpoint_arguments,
    service_operations,
    stack_documentation_for_route,
)
from stackemic.security.redaction import redact_request_text

from ..command import CliCommandResult, CompiledLocalCommand
from ..errors import CliInvocationError
from ..projection.mapping import CliRouteMapping
from ..request import _json_annotation_mode
from .bundle import _run_with_lifespan
from .invocation import invoke_command_sync
from .rendering import render_result
from .service_commands import request_service_command

_IDEMPOTENCY_PARAMETER = "idempotency_key"
_IDEMPOTENCY_HEADER = "idempotency-key"


class _LifespanGroupMixin:
    """Lease application runtime around one complete native Click invocation."""

    _stackemic_application_lifespan: Any = None

    def invoke(self, ctx: Any) -> Any:
        def invoke_group() -> Any:
            return cast(Any, super(_LifespanGroupMixin, self)).invoke(ctx)

        return _run_with_lifespan(
            self._stackemic_application_lifespan,
            invoke_group,
        )


def _managed_group_class(native_cls: Any, coordinator: Any) -> Any:
    """Compose lifecycle ownership with an authored Typer group class."""
    if getattr(native_cls, "_stackemic_lifespan_composed", False):
        return native_cls
    managed_cls = type(
        f"StackemicManaged{getattr(native_cls, '__name__', 'TyperGroup')}",
        (_LifespanGroupMixin, native_cls),
        {"_stackemic_application_lifespan": coordinator},
    )
    setattr(managed_cls, "_stackemic_lifespan_composed", True)
    return managed_cls


class _LiteralChoice(Enum):
    """Base of the Enums synthesized for ``Literal`` endpoint parameters.

    Typer renders an Enum as a native Click choice. Members never reach the
    endpoint: ``_endpoint_value`` converts them back to the raw literal value.
    """


def _literal_choice(values: tuple[Any, ...]) -> type[_LiteralChoice] | None:
    """Return the choice Enum for homogeneous ``str`` or ``int`` literal values."""
    if all(type(value) is str for value in values) or all(type(value) is int for value in values):
        # ``Literal[0, 1]`` and ``Literal[False, True]`` compare equal, so the
        # cache key carries each value's type.
        return _typed_literal_choice(tuple((type(value), value) for value in values))
    # Mixed, boolean, ``None``, bytes, and Enum literals have no single Click
    # converter. They stay text and the request layer validates the value.
    return None


@cache
def _typed_literal_choice(typed_values: tuple[tuple[type, Any], ...]) -> type[_LiteralChoice]:
    # Typer reads only member values. Generated names keep values such as
    # ``mro`` or ``_x_`` clear of the names Enum reserves.
    factory: Any = _LiteralChoice
    names = [(f"v{index}", value) for index, (_, value) in enumerate(typed_values)]
    return cast(type[_LiteralChoice], factory("LiteralChoice", names))


def _endpoint_value(value: Any) -> Any:
    """Convert synthesized literal choices back to the endpoint's raw values."""
    if isinstance(value, _LiteralChoice):
        return value.value
    if isinstance(value, (list, tuple)):
        return type(value)(_endpoint_value(item) for item in value)
    return value


def _typer_annotation(annotation: Any) -> Any:
    """Keep endpoint annotations native to Typer whenever possible."""
    if annotation is inspect.Parameter.empty:
        return str
    # ``Any`` has no Click converter.  Untyped endpoint values remain strings,
    # which is Typer's documented fallback for an unannotated parameter.
    if annotation is Any:
        return str
    try:
        from pydantic import BaseModel

        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            # Stackemic structured request parameters are JSON values.  The
            # invocation layer performs model validation after CLI parsing.
            return str
    except (ImportError, TypeError):
        pass
    origin = get_origin(annotation)
    if origin is Literal:
        return _literal_choice(get_args(annotation)) or str
    if annotation is dict or annotation is Mapping or origin in {dict, Mapping}:
        # Typer has no mapping converter. Decode JSON in the request layer and
        # retain the endpoint annotation for normal execution validation.
        return str
    if origin in {list, set, tuple}:
        args = get_args(annotation)
        if not args:
            return annotation
        projected = tuple(_typer_annotation(arg) for arg in args)
        if any(get_origin(item) is not None for item in projected):
            # Typer has no converter for nested containers or optional items.
            return str
        if all(item is not str or arg is str for item, arg in zip(projected, args, strict=True)):
            return origin[projected]
        return str
    if isinstance(annotation, type) and issubclass(
        annotation,
        (Enum, Path, date, datetime, time, UUID),
    ):
        return annotation
    if annotation in {str, int, float, bool, date, datetime, time, UUID}:
        return annotation
    if origin is not None:
        args = get_args(annotation)
        if origin is type(None):
            return annotation
        projected = tuple(_typer_annotation(arg) for arg in args)
        if any(item is str for item in projected):
            return str
        if origin not in (Union, UnionType) or projected == args:
            return annotation
        # Typer converts only ``X | None``. Wider unions stay text so the
        # request layer validates the value against every member.
        values = [item for item in projected if item is not type(None)]
        return Union[projected] if len(values) == 1 else str
    if isinstance(annotation, type) and annotation.__module__ == "builtins":
        return annotation
    # Custom classes have no Click converter.  Keep JSON-shaped endpoint
    # parameters as strings for invocation-layer validation.
    return str


def _common_argument_overrides(mapping: CliRouteMapping) -> dict[str, dict[str, Any]] | None:
    """Common argument options compiled from the flat endpoint definition.

    The CLI compiler already split ``flags``/``positional`` and native
    parameter presentation out of the authored ``arguments``; only SDK
    semantic fields reach the shared argument resolver.
    """

    cli_arguments = mapping.cli_options.arguments if mapping.cli_options is not None else None
    return dict(cast("Mapping[str, Any]", cli_arguments)) or None


def _native_default(argument: Any, options: Any) -> Any:
    """Render the resolved contract default as a native Typer default.

    Defaults and required state come only from the resolved argument contract;
    authored CLI parameter options contribute presentation only. The resolved
    description is the final public argument help, so an explicitly suppressed
    description publishes no native help text and cannot fall back to the
    graph value. Hidden arguments never reach native Option/Argument
    construction.
    """

    import typer

    kind = (
        options.kind
        if options is not None and options.kind is not None
        else ("argument" if argument.path else "option")
    )
    factory = typer.Argument if kind == "argument" else typer.Option
    decls = tuple(options.param_decls or ()) if options is not None else ()
    native_options = dict(options.native_options) if options is not None else {}
    if argument.description is not None:
        native_options["help"] = argument.description
    default = ... if argument.required else argument.default
    json_mode = (
        _json_annotation_mode(argument.annotation)
        if _typer_annotation(argument.annotation) is str
        else None
    )
    if json_mode is not None:
        native_options.setdefault("metavar", "JSON" if json_mode == "required" else "TEXT|JSON")
    if (
        default is not ...
        and default is not None
        and not isinstance(default, str)
        and json_mode is not None
    ):
        from pydantic import TypeAdapter

        # Click converts defaults through the same text parser as supplied
        # options. Preserve JSON syntax and typed values such as dates.
        default = TypeAdapter(argument.annotation).dump_json(default).decode("utf-8")
    return factory(default, *decls, **native_options)


def _with_idempotency_key(
    context: ApplicationInvocationContext, key: str | None
) -> ApplicationInvocationContext:
    """Give one run its key: the option, the key of the launcher, or a new key."""

    if key is None:
        key = context.headers.get(_IDEMPOTENCY_HEADER) or str(uuid4())
    if not key.strip():
        raise CliInvocationError(
            "--idempotency-key must not be empty.", status=400, code="idempotency_key_required"
        )
    try:
        return replace(context, headers={**context.headers, _IDEMPOTENCY_HEADER: key})
    except ValueError:
        raise CliInvocationError(
            "--idempotency-key must contain only printable ASCII characters.",
            status=422,
            code="invalid_cli_arguments",
        ) from None


def _build_callback(
    mapping: CliRouteMapping,
    ctx: Any,
    *,
    print_result: bool = False,
    surface_name: str = "cli",
) -> Any:
    import typer

    route_spec = mapping.route_spec
    route_id = str(getattr(route_spec, "id", "") or "")
    arguments = resolve_endpoint_arguments(
        ctx,
        route_spec,
        arguments=_common_argument_overrides(mapping),
        interface="cli",
        surface_name=surface_name,
        selector=route_id,
    )
    refuse_required_uploads(arguments, route_spec, interface="cli", surface_name=surface_name)
    parameter_options = dict(mapping.cli_options.parameters) if mapping.cli_options else {}
    hidden_named = sorted(
        argument.name
        for argument in arguments
        if argument.hidden and argument.name in parameter_options
    )
    if hidden_named:
        raise ValueError(
            "CLI transport options cannot be applied to hidden argument(s): "
            + ", ".join(hidden_named)
        )
    exposed_names = {argument.public_name for argument in arguments if not argument.hidden}
    takes_idempotency_key = bool(getattr(route_spec, "idempotency_enabled", False))
    if takes_idempotency_key and _IDEMPOTENCY_PARAMETER in exposed_names:
        raise ValueError(
            f"CLI surface {surface_name!r} endpoint {route_id!r}: argument "
            f"{_IDEMPOTENCY_PARAMETER!r} is reserved for the key of an idempotent command. "
            'Rename it with arguments={...: {"name": "request_key"}}.'
        )
    renderer_parameter = "_stackemic_output"
    while renderer_parameter in exposed_names:
        renderer_parameter = f"_{renderer_parameter}"
    context_parameter = "_stackemic_context"
    while context_parameter in exposed_names:
        context_parameter = f"_{context_parameter}"

    def _cmd(**kwargs: Any) -> str | int:
        output = kwargs.pop(renderer_parameter, None)
        typer_context = kwargs.pop(context_parameter)
        invocation_context = typer_context.obj
        if not isinstance(invocation_context, ApplicationInvocationContext):
            invocation_context = ApplicationInvocationContext(provenance="direct-cli")
        if takes_idempotency_key:
            invocation_context = _with_idempotency_key(
                invocation_context, kwargs.pop(_IDEMPOTENCY_PARAMETER, None)
            )
        kwargs = {name: _endpoint_value(value) for name, value in kwargs.items()}
        try:
            payload = bind_endpoint_arguments(
                arguments,
                kwargs,
                interface="cli",
                surface_name=surface_name,
                selector=route_id,
            )
        except EndpointBindingError as exc:
            raise CliInvocationError(str(exc), status=422, code="invalid_cli_arguments") from None
        # Without a runtime service behind this process, the endpoint runs here.
        run_in_service = service_operations() if mapping.run_in == "service" else None
        if run_in_service is not None:
            result = request_service_command(
                run_in_service,
                application=surface_name,
                mapping=mapping,
                kwargs=payload,
                output=output,
                invocation_context=invocation_context,
            )
        else:
            result = invoke_command_sync(
                mapping=mapping,
                kwargs=payload,
                ctx=ctx,
                output=output,
                invocation_context=invocation_context,
            )
        if print_result and result:
            print(redact_request_text(invocation_context.build_transport_request(), result))
        return 0 if print_result else result

    sig_params: list[inspect.Parameter] = [
        inspect.Parameter(
            context_parameter,
            inspect.Parameter.KEYWORD_ONLY,
            annotation=typer.Context,
        )
    ]
    for argument in arguments:
        if argument.hidden:
            continue
        sig_params.append(
            inspect.Parameter(
                argument.public_name,
                inspect.Parameter.KEYWORD_ONLY,
                default=_native_default(argument, parameter_options.get(argument.name)),
                annotation=_typer_annotation(argument.annotation),
            )
        )
    if takes_idempotency_key:
        sig_params.append(
            inspect.Parameter(
                _IDEMPOTENCY_PARAMETER,
                inspect.Parameter.KEYWORD_ONLY,
                default=typer.Option(
                    None,
                    "--idempotency-key",
                    help="Key of this change. Use the same key again to retry it safely. "
                    "Default: a new key for each run.",
                ),
                annotation=str | None,
            )
        )
    sig_params.append(
        inspect.Parameter(
            renderer_parameter,
            inspect.Parameter.KEYWORD_ONLY,
            default=typer.Option(mapping.output, "--output"),
            annotation=str,
        )
    )
    setattr(_cmd, "__signature__", inspect.Signature(parameters=sig_params))
    return _cmd


def _build_native_callback(command: CompiledLocalCommand) -> Any:
    handler = command.handler

    def _cmd(**kwargs: Any) -> str | int:
        result = handler(**kwargs)
        if inspect.isawaitable(result):
            result = _await_native_result(result)
        if isinstance(result, CliCommandResult):
            rendered = render_result(result.data, output=command.output)
            if rendered:
                print(rendered)
            return result.exit_code
        return render_result(result, output=command.output)

    try:
        signature = inspect.signature(handler, eval_str=True)
    except (NameError, TypeError, ValueError) as exc:
        raise TypeError(
            f"Cannot resolve the handler signature for CLI command {' '.join(command.path)}: {exc}"
        ) from exc
    setattr(_cmd, "__signature__", signature)
    _cmd.__name__ = getattr(handler, "__name__", "command")
    _cmd.__doc__ = command.description
    return _cmd


def _await_native_result(value: Any) -> Any:
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    async def _resolve() -> Any:
        return await value

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None and loop.is_running():
        context = copy_context()
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="stackemic-cli") as executor:
            return executor.submit(context.run, asyncio.run, _resolve()).result()
    return asyncio.run(_resolve())


def _validate_command_paths(paths: tuple[tuple[str, ...], ...]) -> None:
    for index, path in enumerate(paths):
        for existing in paths[:index]:
            shared_length = min(len(path), len(existing))
            if path[:shared_length] == existing[:shared_length]:
                raise ValueError(
                    f"Conflicting CLI command paths: {' '.join(existing)} and {' '.join(path)}."
                )


def build_typer_app(
    mappings: tuple[CliRouteMapping, ...],
    ctx: Any,
    *,
    native_commands: tuple[CompiledLocalCommand, ...] = (),
    typer_app_name: str = "app",
    native_options: dict[str, Any] | None = None,
) -> Any:
    import typer

    app_options = dict(native_options or {})
    owner_app = getattr(getattr(ctx, "bindings", None), "owner_app", None)
    from stackemic.adapters.sdk import application_lifespan_for

    application_lifespan = application_lifespan_for(owner_app) if owner_app is not None else None
    native_cls = app_options.get("cls")
    if native_cls is None:
        native_cls = typer.core.TyperGroup
    app_options["cls"] = _managed_group_class(native_cls, application_lifespan)
    print_managed_results = bool(app_options.pop("managed_output", False))
    callback = app_options.pop("callback", None)
    callback_options = dict(app_options.pop("callback_options", {}) or {})
    if "cls" in callback_options:
        callback_cls = callback_options["cls"]
        if callback_cls is None:
            callback_cls = typer.core.TyperGroup
        callback_options["cls"] = _managed_group_class(callback_cls, application_lifespan)
    group_options = dict(app_options.pop("groups", {}) or {})

    def inferred_help(selected: tuple[CliRouteMapping, ...]) -> str:
        if not selected:
            return ""
        owners = [stack_documentation_for_route(ctx, mapping.route_spec) for mapping in selected]
        if any(owner is None for owner in owners):
            return ""
        if len({owner[0] for owner in owners if owner is not None}) != 1:
            return ""
        owner = owners[0]
        return render_endpoint_help(owner[1], owner[2]) if owner is not None else ""

    if not native_commands and not (callback is not None and "help" in callback_options):
        root_help = inferred_help(mappings)
        if root_help:
            app_options.setdefault("help", root_help)
    app_options.setdefault("name", typer_app_name)
    app_options.setdefault("pretty_exceptions_enable", False)
    app_options.setdefault("rich_markup_mode", "rich")
    app = typer.Typer(**app_options)
    if callback is not None:
        if not callable(callback):
            raise TypeError("Typer application callback must be callable.")
        app.callback(**callback_options)(callback)

    definitions = [
        (
            mapping.command,
            _build_callback(
                mapping,
                ctx,
                print_result=print_managed_results,
                surface_name=typer_app_name,
            ),
            mapping.description,
        )
        for mapping in mappings
    ]
    definitions.extend(
        (
            cast(tuple[str, ...], command.path),
            _build_native_callback(command),
            command.description,
        )
        for command in native_commands
    )
    _validate_command_paths(tuple(path for path, _callback, _description in definitions))
    available_groups = {
        " ".join(path[:depth])
        for path, _callback, _description in definitions
        for depth in range(1, len(path))
    }
    configured_groups = {key if isinstance(key, str) else " ".join(key) for key in group_options}
    unknown_groups = configured_groups - available_groups
    if unknown_groups:
        raise ValueError(
            "Typer options reference unknown command group(s): " + ", ".join(sorted(unknown_groups))
        )
    if callback is None:
        # Keep one-command applications as command groups.  This preserves
        # authored command paths instead of Typer collapsing one command into
        # root invocation.
        app.callback(**callback_options)(lambda: None)

    groups: dict[tuple[str, ...], typer.Typer] = {(): app}
    for path, callback, description in definitions:
        for depth in range(1, len(path)):
            prefix = path[:depth]
            if prefix in groups:
                continue
            group_name = prefix[-1]
            configured = group_options.get(" ".join(prefix), group_options.get(prefix, {}))
            if configured is None:
                configured = {}
            if not isinstance(configured, dict):
                raise TypeError(f"Typer group options for '{' '.join(prefix)}' must be a mapping.")
            configured = dict(configured)
            if depth == 1 and not any(command.path[:1] == prefix for command in native_commands):
                members = tuple(mapping for mapping in mappings if mapping.command[:1] == prefix)
                group_help = inferred_help(members)
                if group_help:
                    configured.setdefault("help", group_help)
            add_options = dict(configured.pop("add_typer", {}) or {})
            configured.setdefault("name", group_name)
            configured.setdefault("pretty_exceptions_enable", False)
            configured.setdefault("rich_markup_mode", "rich")
            group = typer.Typer(**configured)
            add_options.setdefault("name", group_name)
            groups[prefix[:-1]].add_typer(group, **add_options)
            groups[prefix] = group
        mapped = next((entry for entry in mappings if tuple(entry.command) == path), None)
        command_options = (
            dict(cast(dict[str, Any], mapped.native_options)) if mapped is not None else {}
        )
        command_options["name"] = path[-1]
        command_options.setdefault("help", description)
        short_help = getattr(mapped, "short_help", None)
        if short_help:
            command_options.setdefault("short_help", short_help)
        groups[path[:-1]].command(**command_options)(callback)

    return app


__all__ = ["build_typer_app"]
