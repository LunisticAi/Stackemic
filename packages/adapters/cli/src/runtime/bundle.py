"""CLI runtime bundle."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from stackemic.adapters.sdk import ApplicationInvocationContext
from stackemic.security.redaction import redact_request_text

from ..errors import CliInvocationError
from ..workspace import bind_cli_workspace
from .rendering import render_error


@dataclass
class CliBundle:
    app_name: str
    typer_app_name: str
    routes: tuple[Any, ...] = ()
    mappings: tuple[Any, ...] = ()
    application_native_commands: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    typer_app: Any = None
    executor: Any = None
    ctx: Any = None
    application_lifespan: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)
    applications: dict[str, Any] = field(default_factory=dict)
    application_mappings: dict[str, tuple[Any, ...]] = field(default_factory=dict)
    # True when the project published the unnamed application.
    default_declared: bool = False
    __stackemic_facade_name__ = "cli"

    def __post_init__(self) -> None:
        self.application_mappings.setdefault(self.typer_app_name, tuple(self.mappings))
        self.application_native_commands.setdefault(self.typer_app_name, ())

    def main(
        self,
        argv: list[str] | tuple[str, ...] | None = None,
        *,
        workspace: Path | str | None = None,
        invocation_context: ApplicationInvocationContext | None = None,
        application: str | None = None,
    ) -> int:
        selected_app = self.typer_app
        selected_name = self.typer_app_name
        if application is None and len(self.applications) > 1 and not self.default_declared:
            available = ", ".join(self.applications)
            raise ValueError(f"CLI application name is required. Available: [{available}]")
        if application is not None:
            selected_name = str(application).strip()
            try:
                selected_app = self.applications[selected_name]
            except KeyError as exc:
                available = ", ".join(self.applications) or "none"
                raise ValueError(
                    f"CLI application '{selected_name}' is not defined. Available: [{available}]"
                ) from exc
        if selected_app is None:
            raise RuntimeError("CliBundle has no Typer application.")
        context = invocation_context or ApplicationInvocationContext(provenance="direct-cli")
        request = context.build_transport_request()
        invocation_workspace = Path.cwd() if workspace is None else workspace

        click_exception, click_abort = _click_errors()

        def invoke() -> str | int | None:
            with bind_cli_workspace(invocation_workspace):
                try:
                    return cast(
                        str | int | None,
                        selected_app(
                            args=list(argv or ()),
                            prog_name=selected_name,
                            standalone_mode=False,
                            obj=context,
                        ),
                    )
                except CliInvocationError as exc:
                    print(redact_request_text(request, render_error(exc)))
                    # Invalid input (400, 422) exits like a usage error.
                    return 2 if exc.status in (400, 422) else 1
                except click_exception as exc:
                    # Non-standalone Typer re-raises usage errors; render them
                    # as standalone mode does and return Click's exit code.
                    _show_click_error(selected_app, exc)
                    return cast(int, exc.exit_code)
                except click_abort:
                    _show_click_abort(selected_app)
                    return 1

        with _request_errors_reported_once():
            result = _run_with_lifespan(self.application_lifespan, invoke)
        if isinstance(result, int):
            return result
        if result:
            print(redact_request_text(request, result))
        return 0

    async def run_service_operation(self, operation: Mapping[str, Any]) -> dict[str, Any]:
        """Run the endpoint of a ``run_in="service"`` command that a CLI worker parsed."""

        from .service_commands import run_service_command

        return await run_service_command(self, operation)

    def to_dict(self) -> dict[str, Any]:
        # Executable command lists exclude disabled endpoints; their visibility
        # evidence stays in the adapter projection instead.
        route_commands = [
            " ".join(mapping.command)
            for mapping in self.application_mappings.get(self.typer_app_name, ())
            if getattr(mapping, "enabled", True)
        ]
        native_commands = [
            " ".join(command.path)
            for command in self.application_native_commands.get(self.typer_app_name, ())
        ]
        commands = [*route_commands, *native_commands]
        application_commands = {
            name: [
                *[
                    " ".join(mapping.command)
                    for mapping in mappings
                    if getattr(mapping, "enabled", True)
                ],
                *(
                    " ".join(command.path)
                    for command in self.application_native_commands.get(name, ())
                ),
            ]
            for name, mappings in self.application_mappings.items()
        }
        return {
            "app_name": self.app_name,
            "typer_app_name": self.typer_app_name,
            "commands": commands,
            "names": commands,
            "route_commands": route_commands,
            "native_commands": native_commands,
            "metadata": dict(self.metadata),
            "applications": tuple(self.applications),
            "application_commands": application_commands,
        }

    def is_read_only(
        self,
        argv: list[str] | tuple[str, ...],
        application: str | None = None,
    ) -> bool:
        tokens = tuple(argv)
        name = self.typer_app_name if application is None else str(application).strip()
        for mapping in self.application_mappings.get(name, ()):
            command = tuple(mapping.command)
            if getattr(mapping, "enabled", True) and tokens[: len(command)] == command:
                return str(getattr(mapping.route_spec, "http_method", "")).upper() == "GET"
        for command in self.application_native_commands.get(name, ()):
            path = tuple(command.path)
            if tokens[: len(path)] == path:
                return bool(command.read_only)
        return False

    def command_category(
        self,
        argv: list[str] | tuple[str, ...],
        application: str | None = None,
    ) -> str:
        tokens = tuple(argv)
        name = self.typer_app_name if application is None else str(application).strip()
        for mapping in self.application_mappings.get(name, ()):
            command = tuple(mapping.command)
            if getattr(mapping, "enabled", True) and tokens[: len(command)] == command:
                return str(mapping.group)
        for command in self.application_native_commands.get(name, ()):
            path = tuple(command.path)
            if tokens[: len(path)] == path:
                return "native"
        return "cli"


__all__ = ["CliBundle"]


@contextmanager
def _request_errors_reported_once() -> Iterator[None]:
    """Keep the log record of a refused command off the terminal: the command prints the error.

    Python prints warnings through ``logging.lastResort`` when the project configures no logging.
    A configured handler still gets each record.
    """

    handler = logging.lastResort
    if handler is None:
        yield
        return

    def visible(record: logging.LogRecord) -> bool:
        refused = getattr(record, "event", None) == "stackemic.request.error"
        return not (refused and record.levelno < logging.ERROR)

    handler.addFilter(visible)
    try:
        yield
    finally:
        handler.removeFilter(visible)


def _click_errors() -> tuple[type[Any], type[Any]]:
    """Return the Click error classes of the installed Typer.

    Recent Typer releases bundle their own Click copy, so the classes come
    from Typer's public exceptions instead of a direct ``click`` import.
    """

    import typer

    click_exception = next(
        base for base in typer.BadParameter.__mro__ if base.__name__ == "ClickException"
    )
    return click_exception, typer.Abort


def _uses_rich_errors(typer_app: Any) -> bool:
    from typer import core

    return bool(getattr(core, "HAS_RICH", False)) and (
        getattr(typer_app, "rich_markup_mode", None) is not None
    )


def _show_click_error(typer_app: Any, exc: Any) -> None:
    if _uses_rich_errors(typer_app):
        from typer import rich_utils

        rich_utils.rich_format_error(exc)
    else:
        exc.show()


def _show_click_abort(typer_app: Any) -> None:
    if _uses_rich_errors(typer_app):
        from typer import rich_utils

        rich_utils.rich_abort_error()
    else:
        import typer

        typer.echo("Aborted!", err=True)


def _run_with_lifespan(coordinator: Any, operation: Any) -> Any:
    if coordinator is None:
        return operation()

    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    async def run() -> Any:
        async with coordinator.lease():
            return operation()

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(run())
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="stackemic-cli") as pool:
        context = copy_context()
        return pool.submit(context.run, asyncio.run, run()).result()
