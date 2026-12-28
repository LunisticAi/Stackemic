"""
Constellation - Composed model pattern.

Allows models to be composed with table template resolution.
Inherits from BaseModel to get HTTP method registration.
"""

from __future__ import annotations

import logging
from typing import Dict, Optional, Type

from ..models.base import BaseModel

logger = logging.getLogger(__name__)


class Constellation(BaseModel):
    """
    Base class for Constellation models.

    Extends BaseModel with table template resolution for composed models.
    Constellations can define HTTP endpoints just like regular models.

    Usage:
        class Versioning(Constellation):
            __tablename__ = "{primary}_versions"

            id: int
            version: int
            data: str

            @GET
            def list_versions(self):
                return []

        # When composed with User model via Stack:
        # __tablename__ becomes "user_versions"
        # Routes are available at /user_versions
    """

    # Resolved values (set during composition)
    _primary_model: Optional[Type] = None
    _resolved_tablename: Optional[str] = None

    # Mark as constellation for Stack detection
    __is_constellation__: bool = True

    @classmethod
    def resolve_templates(cls, primary: Type) -> None:
        """
        Resolve table name templates with the primary model.

        Supports:
        - {main} -> primary model name (lowercase) [alias for {primary}]
        - {primary} -> primary model name (lowercase)
        - {primary_name} -> primary model class name (e.g., "User")
        - {primary_table} -> primary model's __tablename__

        Args:
            primary: The primary model to resolve against
        """
        cls._primary_model = primary

        tablename = getattr(cls, "__tablename__", None)
        if tablename and isinstance(tablename, str):
            primary_lower = primary.__name__.lower()
            primary_name = primary.__name__
            primary_table = getattr(primary, "__tablename__", primary_lower)

            resolved = tablename.format(
                main=primary_lower,
                primary=primary_lower,
                primary_name=primary_name,
                primary_table=primary_table,
            )
            cls._resolved_tablename = resolved
            cls.__tablename__ = resolved

            if cls._is_concrete_mapped_model() and "__table__" not in cls.__dict__:
                cls._validate_concrete_model_contract()
                cls._ensure_orm_mapping()

            logger.debug(f"Resolved {cls.__name__}.__tablename__ = {resolved}")

    @classmethod
    def get_tablename(cls) -> str:
        """Get the resolved table name."""
        return cls._resolved_tablename or cls.__tablename__ or cls.__name__.lower()

    @classmethod
    def get_primary(cls) -> Optional[Type]:
        """Get the primary model this Constellation was resolved with."""
        return cls._primary_model

    @classmethod
    def get_ingested_models(cls) -> Dict[str, Type]:
        """Get models that this Constellation ingests."""
        return {}


def Constellation_factory(*models: Type) -> Type:
    """
    Create a Constellation class from model classes.

    Similar to Stack but designed for Constellation composition.

    Args:
        *models: Model classes to compose

    Returns:
        A new Constellation class
    """
    if not models:
        raise ValueError("Constellation requires at least one model")

    primary = models[0]

    class _ConstellationComposed(Constellation):
        _factory_models = models
        _primary_model = primary

        @classmethod
        def get_ingested_models(cls) -> Dict[str, Type]:
            return {m.__name__: m for m in models}

    # Resolve templates for all Constellation models.
    for model in models[1:]:
        if hasattr(model, "resolve_templates"):
            model.resolve_templates(primary)

    return _ConstellationComposed


def resolve_table_template(template: str, primary: Type) -> str:
    """
    Resolve a table name template.

    Supports:
    - {main} -> primary model name (lowercase)
    - {primary} -> primary model name (lowercase)
    - {primary_name} -> primary model class name
    - {primary_table} -> primary model's __tablename__

    Args:
        template: Template string with placeholders
        primary: The primary model

    Returns:
        Resolved table name
    """
    primary_lower = primary.__name__.lower()
    primary_name = primary.__name__
    primary_table = getattr(primary, "__tablename__", primary_lower)

    return template.format(
        main=primary_lower,
        primary=primary_lower,
        primary_name=primary_name,
        primary_table=primary_table,
    )
