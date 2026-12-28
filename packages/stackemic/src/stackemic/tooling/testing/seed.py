"""
# Seed - Test Data Seeding Module

# ARCHITECTURE RESPONSIBILITIES:
# - Provide a clean, fluent API for seeding test data
# - Support creating instances with auto-generated or custom values
# - Enable repeatable, isolated test data scenarios
# - Integrate with SQLAlchemy sessions and Stackemic models

# RESPONSIBILITIES:
# ✅ Seed: Class for creating and managing test data
# ✅ seed: Decorator for creating reusable data fixtures
# ✅ SeedBuilder: Fluent builder for complex seeding scenarios
# ✅ SeedError: Custom exception for seeding failures

# NOT RESPONSIBLE FOR:
# ❌ Database schema management
# ❌ Migrations
# ❌ Production data management
"""

from __future__ import annotations

import random
import string
import uuid
import warnings
from contextlib import contextmanager
from dataclasses import dataclass
from functools import wraps
from typing import (
    Any,
    Callable,
    Dict,
    Iterator,
    List,
    Optional,
    Type,
    TypeVar,
    Union,
)

from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

T = TypeVar("T")


class SeedError(Exception):
    """Raised when seeding fails."""

    pass


@dataclass
class SeedConfig:
    """Configuration for seeding behavior."""

    auto_commit: bool = True
    id_prefix: str = ""
    random_seed: Optional[int] = None


class Seed:
    """Class for creating and managing test data.

    Provides a clean, fluent API for seeding test data in tests.

    Example usage:

        from stackemic.tooling.testing import Seed

        # Basic usage
        seeder = Seed(session)
        user = seeder.create(User, name="Test User", email="test@example.com")

        # Create multiple instances
        users = seeder.create_many(User, count=5, name_template="User {i}")

        # With auto-generated values
        user = seeder.create(User,
            name=Seed.random_string(10),
            email=Seed.random_email(),
        )

        # Using a factory function
        @seeder.factory(User)
        def create_user(i: int) -> dict:
            return {"name": f"User {i}", "email": f"user{i}@test.com"}

        users = create_user(count=3)
    """

    def __init__(
        self,
        session: Any,
        *,
        config: Optional[SeedConfig] = None,
    ):
        """Initialize the Seed instance.

        Args:
            session: SQLAlchemy session or Stackemic Session proxy
            config: Optional seeding configuration
        """
        self.session = session
        self.config = config or SeedConfig()
        self._created: List[Any] = []

        if self.config.random_seed is not None:
            random.seed(self.config.random_seed)

    def create(
        self,
        model_class: Type[T],
        *,
        commit: Optional[bool] = None,
        **kwargs: Any,
    ) -> T:
        """Create a single instance of a model.

        Args:
            model_class: The model class to instantiate
            commit: Whether to commit (defaults to config.auto_commit)
            **kwargs: Field values for the instance

        Returns:
            The created instance

        Example:
            user = seeder.create(User, name="Test", email="test@test.com")
        """
        try:
            # Resolve any callable values (like Seed.random_string())
            resolved_kwargs = self._resolve_values(kwargs)

            # Create instance
            instance = model_class(**resolved_kwargs)

            # Add to session
            self.session.add(instance)
            self._created.append(instance)

            # Commit if configured
            should_commit = commit if commit is not None else self.config.auto_commit
            if should_commit:
                self.session.commit()
                # Refresh to get auto-generated values
                try:
                    self.session.refresh(instance)
                except Exception:
                    pass

            return instance

        except Exception as e:
            raise SeedError(f"Failed to create {model_class.__name__}: {e}") from e

    def create_many(
        self,
        model_class: Type[T],
        count: int,
        *,
        commit: Optional[bool] = None,
        **kwargs: Any,
    ) -> List[T]:
        """Create multiple instances of a model.

        Args:
            model_class: The model class to instantiate
            count: Number of instances to create
            commit: Whether to commit (defaults to config.auto_commit)
            **kwargs: Field values (can use {i} for index substitution)

        Returns:
            List of created instances

        Example:
            users = seeder.create_many(User, count=5,
                name="User {i}",
                email="user{i}@test.com"
            )
        """
        instances = []
        for i in range(count):
            # Substitute {i} in string values
            resolved_kwargs = {}
            for key, value in kwargs.items():
                if isinstance(value, str) and "{i}" in value:
                    resolved_kwargs[key] = value.format(i=i)
                else:
                    resolved_kwargs[key] = value

            instance = self.create(model_class, commit=False, **resolved_kwargs)
            instances.append(instance)

        # Commit all at once if configured
        should_commit = commit if commit is not None else self.config.auto_commit
        if should_commit:
            self.session.commit()
            # Refresh all instances
            for instance in instances:
                try:
                    self.session.refresh(instance)
                except Exception:
                    pass

        return instances

    def factory(
        self,
        model_class: Type[T],
    ) -> Callable[[Callable[[int], Dict[str, Any]]], Callable[..., Union[T, List[T]]]]:
        """Decorator to create a factory function for a model.

        Args:
            model_class: The model class the factory creates

        Returns:
            Decorator that transforms a function into a factory

        Example:
            @seeder.factory(User)
            def create_user(i: int) -> dict:
                return {"name": f"User {i}", "email": f"user{i}@test.com"}

            # Create one user
            user = create_user()

            # Create multiple users
            users = create_user(count=3)
        """

        def decorator(fn: Callable[[int], Dict[str, Any]]) -> Callable[..., Union[T, List[T]]]:
            @wraps(fn)
            def wrapper(
                *,
                count: int = 1,
                commit: Optional[bool] = None,
                **extra_kwargs: Any,
            ) -> Union[T, List[T]]:
                if count == 1:
                    kwargs = fn(0)
                    kwargs.update(extra_kwargs)
                    return self.create(model_class, commit=commit, **kwargs)
                else:
                    instances = []
                    for i in range(count):
                        kwargs = fn(i)
                        kwargs.update(extra_kwargs)
                        instance = self.create(model_class, commit=False, **kwargs)
                        instances.append(instance)

                    should_commit = commit if commit is not None else self.config.auto_commit
                    if should_commit:
                        self.session.commit()
                        for inst in instances:
                            try:
                                self.session.refresh(inst)
                            except Exception:
                                pass

                    return instances

            return wrapper

        return decorator

    def cleanup(self, rollback: bool = True) -> None:
        """Clean up all created instances.

        Args:
            rollback: If True, rollback the session, which keeps committed rows.
                If False, also delete the created rows that are stored.
        """
        if rollback:
            try:
                self.session.rollback()
            except Exception:
                pass
        else:
            self.session.rollback()  # The test can leave a failed transaction.
            stored = [
                (type(item), inspect(item).identity)
                for item in self._created
                if inspect(item).persistent
            ]
            remaining = self._delete_rows(list(reversed(stored)))
            if stored:
                self.session.commit()
            self._created.clear()
            if remaining:
                rows = ", ".join(f"{model.__name__} {identity}" for model, identity in remaining)
                warnings.warn(
                    f"These seeded rows stay in the database: {rows}. "
                    "A row that the test created refers to them, or they refer to each other. "
                    "Delete that row, or clear such a reference, in the test.",
                    UserWarning,
                    stacklevel=2,
                )

        self._created.clear()

    def _delete_rows(self, rows: list[tuple[type, Any]]) -> list[tuple[type, Any]]:
        """Delete ``rows``, and return those that another stored row still needs."""

        while rows:
            refused = []
            for model, identity in rows:
                row = self.session.get(model, identity, populate_existing=True)
                if row is None:  # The test deleted it.
                    continue
                try:
                    with self.session.begin_nested():
                        self.session.delete(row)
                except IntegrityError:
                    refused.append((model, identity))
            if len(refused) == len(rows):
                break
            rows = refused  # Seeded rows can refer to each other in any order.
        return rows

    def _resolve_values(self, kwargs: Dict[str, Any]) -> Dict[str, Any]:
        """Resolve callable values in kwargs."""
        resolved = {}
        for key, value in kwargs.items():
            if callable(value) and hasattr(value, "_seed_generator"):
                resolved[key] = value()
            else:
                resolved[key] = value
        return resolved

    # --- Static value generators ---

    @staticmethod
    def random_string(length: int = 10, *, prefix: str = "") -> Callable[[], str]:
        """Generate a random alphanumeric string.

        Args:
            length: Length of the random part
            prefix: Optional prefix

        Returns:
            Callable that generates the string
        """

        def generator() -> str:
            chars = string.ascii_letters + string.digits
            random_part = "".join(random.choice(chars) for _ in range(length))
            return f"{prefix}{random_part}"

        generator._seed_generator = True  # type: ignore
        return generator

    @staticmethod
    def random_email(domain: str = "test.example.com") -> Callable[[], str]:
        """Generate a random email address.

        Args:
            domain: Email domain

        Returns:
            Callable that generates the email
        """

        def generator() -> str:
            local = "".join(random.choice(string.ascii_lowercase) for _ in range(8))
            return f"{local}@{domain}"

        generator._seed_generator = True  # type: ignore
        return generator

    @staticmethod
    def random_int(min_val: int = 0, max_val: int = 1000) -> Callable[[], int]:
        """Generate a random integer.

        Args:
            min_val: Minimum value (inclusive)
            max_val: Maximum value (inclusive)

        Returns:
            Callable that generates the integer
        """

        def generator() -> int:
            return random.randint(min_val, max_val)

        generator._seed_generator = True  # type: ignore
        return generator

    @staticmethod
    def random_uuid() -> Callable[[], str]:
        """Generate a random UUID string.

        Returns:
            Callable that generates the UUID
        """

        def generator() -> str:
            return str(uuid.uuid4())

        generator._seed_generator = True  # type: ignore
        return generator

    @staticmethod
    def sequence(start: int = 1, prefix: str = "") -> Iterator[str]:
        """Generate a sequence of numbered strings.

        Args:
            start: Starting number
            prefix: Optional prefix

        Yields:
            Numbered strings
        """
        i = start
        while True:
            yield f"{prefix}{i}"
            i += 1


def seed(
    stack_or_session: Any,
    *,
    auto_commit: bool = True,
) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """Decorator for creating reusable data fixtures.

    The decorated function receives a Seed instance as its first argument.

    Args:
        stack_or_session: Session or session-providing object.
        auto_commit: Whether to auto-commit created data

    Returns:
        Decorator

    Example:
        @seed(stack)
        def create_test_users(seeder: Seed, count: int = 5) -> List[User]:
            return seeder.create_many(User, count, name="User {i}")

        # In tests:
        users = create_test_users(count=10)
    """

    def decorator(fn: Callable[..., T]) -> Callable[..., T]:
        @wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            # Get session from stack or use directly
            if hasattr(stack_or_session, "get_session"):
                session = stack_or_session.get_session()
            elif hasattr(stack_or_session, "session"):
                session = stack_or_session.session
            else:
                session = stack_or_session

            config = SeedConfig(auto_commit=auto_commit)
            seeder = Seed(session, config=config)

            return fn(seeder, *args, **kwargs)

        return wrapper

    return decorator


@contextmanager
def seeded_context(
    session: Any,
    *,
    auto_commit: bool = True,
    cleanup_on_exit: bool = True,
) -> Iterator[Seed]:
    """Context manager for seeding data with automatic cleanup.

    Args:
        session: SQLAlchemy session
        auto_commit: Whether to auto-commit created data
        cleanup_on_exit: Whether to cleanup on context exit

    Yields:
        Seed instance

    Example:
        with seeded_context(session) as seeder:
            user = seeder.create(User, name="Test")
            # ... test code ...
        # Automatically cleaned up
    """
    config = SeedConfig(auto_commit=auto_commit)
    seeder = Seed(session, config=config)

    try:
        yield seeder
    finally:
        if cleanup_on_exit:
            # A rollback alone keeps each row that a commit already stored.
            seeder.cleanup(rollback=False)


__all__ = ["Seed", "SeedConfig", "SeedError", "seed", "seeded_context"]
