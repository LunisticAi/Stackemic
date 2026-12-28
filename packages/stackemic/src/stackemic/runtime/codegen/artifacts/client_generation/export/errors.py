from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class ExportContractError(RuntimeError):
    """Raised when required export contract operations fail."""

    message: str
    code: str = "export_contract_failed"
    details: dict[str, Any] | None = None

    def __str__(self) -> str:
        return self.message


class ExportMetadataError(ExportContractError):
    """Raised when required metadata extraction/build fails."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message=message, code="export_metadata_failed", details=details)


__all__ = ["ExportContractError", "ExportMetadataError"]
