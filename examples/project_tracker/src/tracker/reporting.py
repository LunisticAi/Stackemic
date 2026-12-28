"""The reporting Orbit: a persistence-free formatter shared by every surface."""

from __future__ import annotations

from typing import Any

from stackemic import Orbit


class ReportFormatter:
    """Turn rows that an endpoint already loaded into a report."""

    def summary(self, tasks: list[Any]) -> dict[str, object]:
        done = sum(1 for task in tasks if task.done)
        return {
            "total": len(tasks),
            "done": done,
            "open": len(tasks) - done,
            # TaskTools adds `label`. Without the plugin, the report shows plain titles.
            "labels": [getattr(task, "label", task.title) for task in tasks],
        }


reporting = Orbit("reporting", ctx={"formatter": ReportFormatter()})
