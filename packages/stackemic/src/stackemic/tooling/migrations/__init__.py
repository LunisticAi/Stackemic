"""Application database upgrade and candidate activation."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from .upgrade import (
        CandidateApplicationUpgradeError,
        reset_development_database,
        upgrade_application_database,
        upgrade_candidate_application,
    )

_EXPORTS = {
    "CandidateApplicationUpgradeError": ".upgrade:CandidateApplicationUpgradeError",
    "reset_development_database": ".upgrade:reset_development_database",
    "upgrade_application_database": ".upgrade:upgrade_application_database",
    "upgrade_candidate_application": ".upgrade:upgrade_candidate_application",
}

__all__ = [
    "CandidateApplicationUpgradeError",
    "reset_development_database",
    "upgrade_application_database",
    "upgrade_candidate_application",
]

__getattr__, __dir__ = lazy_exports(__name__, _EXPORTS)
