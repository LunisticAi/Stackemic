"""Feature handlers for the Stackemic LSP server."""

from .commands import register_command_handlers
from .completion import register_completion_handlers
from .diagnostics import register_diagnostic_handlers
from .hover import register_hover_handlers
from .inlay_hints import register_inlay_hint_handlers
from .semantic_tokens import register_semantic_tokens_handlers
from .symbols import register_symbol_handlers

__all__ = [
    "register_command_handlers",
    "register_completion_handlers",
    "register_diagnostic_handlers",
    "register_hover_handlers",
    "register_inlay_hint_handlers",
    "register_symbol_handlers",
    "register_semantic_tokens_handlers",
]
