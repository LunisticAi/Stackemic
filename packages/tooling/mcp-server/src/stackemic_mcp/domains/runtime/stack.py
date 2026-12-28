"""Route-only Stackemic surface for local runtime control."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from stackemic import GET, POST, BaseModel, Stack
from stackemic.errors import StackemicError, ValidationError

from ...integrations.runtime_control import RuntimeUnavailable

_Result = TypeVar("_Result")


def _call(operation: Callable[[], _Result]) -> _Result:
    try:
        return operation()
    except StackemicError:
        raise
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    except (OSError, RuntimeError) as exc:
        raise RuntimeUnavailable(str(exc)) from exc


class Runtime(Stack(BaseModel)):  # type: ignore[misc]
    """Runtime tools using request-scoped ``self.ctx.runtime``."""

    __route__ = "runtime"

    @GET("apps")
    def apps(self) -> dict[str, Any]:
        """List the applications that this server knows, and say which of them it can start."""

        return _call(self.ctx.runtime.apps)

    @GET("instances")
    def instances(
        self,
        page: int = 1,
        per_page: int = 50,
        query: str | None = None,
    ) -> dict[str, Any]:
        """List the application processes that run now, with their process id and start time."""

        return _call(lambda: self.ctx.runtime.instances(page=page, per_page=per_page, query=query))

    @GET("status")
    def status(self, app_name: str) -> dict[str, Any]:
        """Show whether one application runs, its process id, and its last error."""

        return _call(lambda: self.ctx.runtime.status(app_name))

    @POST("start")
    def start(self, app_name: str) -> dict[str, Any]:
        """Start one application of a trusted project, or return the runtime that already runs."""

        return _call(lambda: self.ctx.runtime.start(app_name))

    @POST("stop")
    def stop(self, app_name: str, timeout_seconds: float = 30) -> dict[str, Any]:
        """Stop the runtime of one application and wait until its process ends."""

        return _call(lambda: self.ctx.runtime.stop(app_name, timeout_seconds=timeout_seconds))

    @POST("restart")
    def restart(self, app_name: str, timeout_seconds: float = 30) -> dict[str, Any]:
        """Stop the runtime of one application, then start it with its current source."""

        return _call(lambda: self.ctx.runtime.restart(app_name, timeout_seconds=timeout_seconds))

    @GET("logs")
    def logs(
        self,
        app_name: str,
        limit: int = 200,
        cursor: str | None = None,
        query: str | None = None,
        level: str | None = None,
        since: str | None = None,
        until: str | None = None,
        request_id: str | None = None,
        logger: str | None = None,
        runtime_generation: str | None = None,
        project_id: str | None = None,
        project_key: str | None = None,
    ) -> dict[str, Any]:
        """Read the newest log records of one application, with filters and a cursor.

        Secrets are removed from each record. ``since`` and ``until`` are ISO 8601 times.
        """

        return _call(
            lambda: self.ctx.runtime.logs(
                app_name,
                limit=limit,
                cursor=cursor,
                query=query,
                level=level,
                since=since,
                until=until,
                request_id=request_id,
                logger=logger,
                runtime_generation=runtime_generation,
                project_id=project_id,
                project_key=project_key,
            )
        )

    @GET("debug")
    def debug(self, app_name: str) -> dict[str, Any]:
        """Collect the status, the running process, and the last log records of one application."""

        return _call(lambda: self.ctx.runtime.debug(app_name))


__all__ = ["Runtime"]
