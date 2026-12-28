"""Swagger adapter configuration."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, init=False)
class SwaggerAdapterConfig:
    """Normalized construction options owned by the Swagger adapter."""

    mount_path: str
    target_base_url: str | None
    title: str | None

    def __init__(
        self,
        *,
        mount_path: str = "/_stackemic/swagger",
        target_base_url: str | None = None,
        title: str | None = None,
    ) -> None:
        object.__setattr__(self, "mount_path", normalize_mount_path(mount_path))
        object.__setattr__(
            self, "target_base_url", normalize_optional_text(target_base_url, "target_base_url")
        )
        object.__setattr__(self, "title", normalize_optional_text(title, "title"))


def normalize_mount_path(mount_path: str) -> str:
    if not isinstance(mount_path, str):
        raise TypeError("SwaggerAdapter.mount_path must be a string.")
    normalized = mount_path.strip()
    if not normalized:
        raise ValueError("SwaggerAdapter.mount_path must not be empty.")
    if not normalized.startswith("/"):
        raise ValueError("SwaggerAdapter.mount_path must be an absolute path starting with '/'.")
    normalized = "/" + normalized.strip("/")
    if normalized == "/":
        raise ValueError("SwaggerAdapter.mount_path must not be root '/'.")
    return normalized


def normalize_optional_text(value: str | None, name: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise TypeError(f"SwaggerAdapter.{name} must be a string or None.")
    normalized = value.strip() if value is not None else None
    return normalized or None


__all__ = ["SwaggerAdapterConfig", "normalize_mount_path", "normalize_optional_text"]
