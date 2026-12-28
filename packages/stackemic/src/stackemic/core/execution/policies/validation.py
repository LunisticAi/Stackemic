"""Validation policy plugin."""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from stackemic.core.errors import ValidationError

from .contracts import PolicyContext, PolicyPlugin
from .normalize import _is_enabled


class ValidationPolicyPlugin(PolicyPlugin):
    name = "validation"

    def __init__(
        self,
        validator: Optional[Callable[[Any, Dict[str, Any], Any, Dict[str, Any]], None]] = None,
    ):
        self._validator = validator

    def before(
        self, context: PolicyContext, config: Dict[str, Any]
    ) -> Optional[Dict[str, str]] | Any:
        if not _is_enabled(config, default=True):
            return None
        if self._validator is None:
            return None
        try:
            return self._validator(context.route_spec, context.payload, context.request, config)
        except ValidationError:
            raise
        except (ValueError, TypeError) as exc:
            raise ValidationError(str(exc), details={"exception_type": type(exc).__name__})
