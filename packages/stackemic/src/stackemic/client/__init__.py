"""HTTP client transport boundary."""

from .exceptions import (
    StackemicHttpError,
    StackemicNetworkError,
    StackemicStartupFailedError,
    StackemicStartupTimeoutError,
    StackemicTimeoutError,
)
from .options import ErrorContext, RequestContext, ResponseContext, StackemicClientOptions
from .transport import over_http

__all__ = [
    "StackemicHttpError",
    "StackemicNetworkError",
    "StackemicStartupFailedError",
    "StackemicStartupTimeoutError",
    "StackemicTimeoutError",
    "StackemicClientOptions",
    "RequestContext",
    "ResponseContext",
    "ErrorContext",
    "over_http",
]
