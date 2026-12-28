"""Authentication context management using context variables.

Provides thread-safe and async-safe access to the current authenticated user
through context variables, enabling decorators and the request policy runtime
to share auth state.
"""

from contextvars import ContextVar, Token
from typing import Any, Generic, Optional, TypeVar

# Type variable for user model
UserT = TypeVar("UserT")

# Context variable for current user
_current_user: ContextVar[Optional[Any]] = ContextVar("current_user", default=None)


def get_current_user() -> Optional[Any]:
    """Get the current authenticated user.

    Returns:
        The current user object if authenticated, None otherwise.

    Example:
        from stackemic.plugins.auth import get_current_user

        user = get_current_user()
        if user:
            print(f"Logged in as {user.email}")
    """
    return _current_user.get()


def set_current_user(user: Optional[Any]) -> Token[Optional[Any]]:
    """Set the current authenticated user.

    This is typically called by Stackemic's auth policy resolver during request
    processing and reset at request completion.

    Args:
        user: The authenticated user object, or None to clear.

    Example:
        # In middleware
        user = await load_user(token)
        context_token = set_current_user(user)
        try:
            response = await call_next(request)
        finally:
            reset_current_user(context_token)
    """
    return _current_user.set(user)


def reset_current_user(token: Token[Optional[Any]]) -> None:
    """Restore the principal that was active before ``set_current_user``.

    Request admission can set the principal on the event loop while the request
    finishes in a worker context copied from it. A token cannot reset a variable
    in another context, so the previous value is restored by assignment there.
    """
    try:
        _current_user.reset(token)
    except ValueError:
        previous = token.old_value
        _current_user.set(None if previous is Token.MISSING else previous)


class CurrentUserProxy(Generic[UserT]):
    """Proxy object that provides attribute access to the current user.

    This allows cleaner DX by accessing user attributes directly:

    Example:
        from stackemic.plugins.auth import current_user

        # Instead of:
        user = get_current_user()
        if user:
            email = user.email

        # You can do:
        email = current_user.email  # Raises if not authenticated
    """

    def __getattr__(self, name: str) -> Any:
        user = get_current_user()
        if user is None:
            from .exceptions import AuthenticationRequired

            raise AuthenticationRequired("No authenticated user in current context")
        return getattr(user, name)

    def __bool__(self) -> bool:
        """Allow truthiness check: if current_user: ..."""
        return get_current_user() is not None

    def __repr__(self) -> str:
        user = get_current_user()
        if user is None:
            return "<CurrentUser: None>"
        return f"<CurrentUser: {user!r}>"

    @property
    def is_authenticated(self) -> bool:
        """Check if a user is currently authenticated."""
        return get_current_user() is not None

    def get(self) -> Optional[UserT]:
        """Get the underlying user object (may be None)."""
        return get_current_user()


# Singleton proxy instance for convenient access
current_user: CurrentUserProxy[Any] = CurrentUserProxy()


__all__ = [
    "get_current_user",
    "set_current_user",
    "reset_current_user",
    "current_user",
    "CurrentUserProxy",
]
