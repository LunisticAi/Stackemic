"""Readiness of a program that an Orbit starts."""

from __future__ import annotations

import shutil
from typing import Any

from stackemic.plugins.sdk import PluginContext, PluginContribution, ReadinessCheck


class RequiredProgram:
    """Plugin that keeps the application not ready while ``program`` is not on ``PATH``."""

    def __init__(self, program: str) -> None:
        self.program = program
        self.name = f"program-{program}"

    def build(self, ctx: PluginContext) -> PluginContribution:
        def available(_app: Any) -> bool:
            return shutil.which(self.program) is not None

        return PluginContribution(
            readiness=(
                ReadinessCheck(
                    name=self.name,
                    run=available,
                    failure_code=f"{self.program}_unavailable",
                ),
            )
        )


__all__ = ["RequiredProgram"]
