"""Base authentication models for Stackemic.

These are abstract base classes that provide common authentication patterns.
Users should extend these classes to create concrete models for their application.

Example:
    from stackemic.plugins.auth import BaseUser

    class User(BaseUser):
        __tablename__ = "users"

        # Add custom fields
        username: str
        profile_image: Optional[str] = None
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar, Optional, Sequence, cast

from sqlalchemy import Column, Integer, String
from stackemic.access import Access
from stackemic.core.models.base import BaseModel

from .context import get_current_user
from .utils import (
    api_key_locator,
    hash_api_key,
    hash_password,
    verify_api_key,
    verify_password,
)


class BaseUser(BaseModel):
    """Abstract base user model with authentication support.

    Provides:
    - Email-based identification
    - Password hashing and verification
    - Active/inactive status
    - Superuser flag
    - Role and permission names through ``granted`` (see BaseUserRole)

    Subclass this to create your application's user model:

        class User(BaseUser):
            __tablename__ = "users"

            username: str
            avatar_url: Optional[str] = None
    """

    # Mark as abstract - subclasses must define __tablename__
    __abstract__ = True
    __serialization_exclude__: ClassVar[frozenset[str]] = frozenset({"hashed_password"})

    # Core fields - subclasses inherit these
    if TYPE_CHECKING:
        # The database numbers the users. A subclass may declare an id of any type.
        id: Any
    else:
        id: int
    email: str
    hashed_password: str
    is_active: bool = True
    is_superuser: bool = False
    token_version: int = cast(
        Any,
        Column(Integer, nullable=False, default=0, server_default="0"),
    )

    def set_password(self, password: str) -> None:
        """Set the user's password (hashes automatically).

        Args:
            password: Plain-text password to hash and store.

        Raises:
            ValueError: If the password is longer than 72 bytes in UTF-8.

        Example:
            user.set_password("newsecurepassword")
            db.commit()
        """
        self.hashed_password = hash_password(password)
        self.token_version = int(self.token_version or 0) + 1

    def verify_password(self, password: str) -> bool:
        """Verify a password against the stored hash.

        Args:
            password: Plain-text password to verify.

        Returns:
            True if password matches, False otherwise.

        Example:
            if user.verify_password(form.password):
                # Login successful
                ...
        """
        return verify_password(password, self.hashed_password)

    @property
    def granted(self) -> tuple[str, ...]:
        """The role and permission names of the rows in ``self.roles``."""
        return tuple(str(item.role) for item in (getattr(self, "roles", None) or ()))

    @classmethod
    def current(cls) -> Optional["BaseUser"]:
        """Get the currently authenticated user.

        Returns:
            The current user if authenticated, None otherwise.

        Example:
            user = User.current()
            if user:
                print(f"Hello, {user.email}!")
        """
        return get_current_user()


class BaseUserRole(BaseModel):
    """Abstract role assignment: one role or permission name that a user holds.

    The names are declared in code with ``Stackemic(access=...)``.

    Example:
        class UserRole(BaseUserRole):
            __tablename__ = "user_roles"

            user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))

        class User(BaseUser):
            __tablename__ = "users"

            roles: Mapped[list[UserRole]] = relationship(
                "UserRole", lazy="selectin", cascade="all, delete-orphan"
            )
    """

    __abstract__ = True

    if TYPE_CHECKING:
        # A subclass may declare the id type, and the user_id type of its user model.
        id: Any
        user_id: Any
    else:
        id: int
        user_id: int
    role: str


def assign_user_roles(
    user: BaseUser, names: Sequence[str], *, access: Access, model: type[BaseUserRole]
) -> None:
    """Give the user exactly these names.

    Each name must be declared, and the grant must meet the requirements.
    """
    access.expand(names, label="user roles")
    role_model: Any = model
    user.roles = [role_model(role=name) for name in sorted(set(names))]  # type: ignore[attr-defined]


class BaseAPIKey(BaseModel):
    """Abstract base API key model for programmatic authentication.

    API keys provide an alternative to user/password authentication,
    useful for scripts, integrations, and service-to-service communication.

    ``AuthConfig(api_keys=APIKey)`` signs a request in as the user ``user_id`` of its
    key. ``APIKeyProvider`` returns the ``user`` attribute of a verified key instead, so
    declare a ``user`` relationship on the concrete model when you call that provider.

    Example:
        class APIKey(BaseAPIKey):
            __tablename__ = "api_keys"

        # Generate API key for user
        from stackemic.plugins.auth import generate_api_key
        key = APIKey(name="Production API", user_id=user.id)
        raw_key = generate_api_key()
        key.set_key(raw_key)
    """

    __abstract__ = True
    __serialization_exclude__: ClassVar[frozenset[str]] = frozenset({"key_hash"})

    if TYPE_CHECKING:
        # A subclass may declare the id type, and the user_id type of its user model.
        id: Any
        user_id: Any
    else:
        id: int
        user_id: int  # Owner of this API key
    key_locator: str = cast(
        Any,
        Column(String(16), nullable=False, unique=True, index=True),
    )
    key_hash: str
    name: str  # Human-readable name for the key
    is_active: bool = True
    last_used_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None

    def set_key(self, raw_key: str) -> None:
        token = str(raw_key or "").strip()
        if not token:
            raise ValueError("raw_key must not be empty")
        self.key_locator = api_key_locator(token)
        self.key_hash = hash_api_key(token)

    def verify_key(self, raw_key: str) -> bool:
        token = str(raw_key or "").strip()
        if not token:
            return False
        if not self.key_locator or not self.key_hash:
            return False
        try:
            locator = api_key_locator(token)
        except ValueError:
            return False
        if self.key_locator != locator:
            return False
        return verify_api_key(token, self.key_hash)

    def is_valid(self) -> bool:
        """Check if the API key is valid (active and not expired).

        Returns:
            True if the key can be used for authentication.
        """
        if not self.is_active:
            return False

        if self.expires_at is not None:
            from datetime import datetime, timezone

            now = datetime.now(timezone.utc)
            # Handle both naive and aware datetimes
            expires = self.expires_at
            if expires.tzinfo is None:
                from datetime import timezone

                expires = expires.replace(tzinfo=timezone.utc)
            if now > expires:
                return False

        return True


__all__ = ["BaseUser", "BaseUserRole", "BaseAPIKey", "assign_user_roles"]
