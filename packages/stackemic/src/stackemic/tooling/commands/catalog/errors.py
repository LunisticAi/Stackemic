from __future__ import annotations


class CatalogGenerationError(RuntimeError):
    """Base typed error for catalog generation failures."""


class ArtifactGenerationError(CatalogGenerationError):
    """Raised when runtime artifact generation fails."""


class OpenApiGenerationError(CatalogGenerationError):
    """Raised when OpenAPI generation fails."""
