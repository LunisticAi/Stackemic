"""Events lifecycle policy plugin."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, Optional

from stackemic.core.errors import EventsPolicyFailed

from ..async_utils import maybe_await
from .contracts import PolicyContext, PolicyPlugin
from .normalize import _is_enabled

_logger = logging.getLogger(__name__)


class EventsPolicyPlugin(PolicyPlugin):
    name = "events"

    def __init__(
        self,
        listener: Optional[Callable[[str, Any, Any], None]] = None,
    ):
        self._listener = listener

    async def _emit(
        self, stage: str, context: PolicyContext, payload: Any, config: Dict[str, Any]
    ) -> None:
        if not _is_enabled(config, default=False):
            return
        if self._listener is None:
            return
        try:
            await maybe_await(self._listener(stage, context.route_spec, payload))
        except Exception as exc:
            if stage in {"pre", "post"}:
                raise EventsPolicyFailed(
                    "Events policy listener failed",
                    stage=stage,
                    event_error=repr(exc),
                )
            _logger.exception(
                "Events policy error-stage listener failed and will not replace request error"
            )

    def before(self, context: PolicyContext, config: Dict[str, Any]) -> Any:
        return self._emit("pre", context, context.payload, config)

    def after(self, context: PolicyContext, config: Dict[str, Any]) -> Any:
        return self._emit("post", context, context.result, config)

    def on_error(self, context: PolicyContext, config: Dict[str, Any]) -> Any:
        return self._emit("error", context, context.error, config)
