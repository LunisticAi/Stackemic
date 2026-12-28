"""Plugin-contributed behavior for the tracker.

``TaskTools`` adds a computed ``label`` property to the ``Task`` model. It contributes no
column, so the database schema never changes, and the property disappears when the plugin is
disabled.
"""

from __future__ import annotations

from typing import Any

from stackemic.plugins.sdk import ModelAugmentation, PluginContext, PluginContribution


class TaskTools:
    """Show each task as one line with a completion mark."""

    name = "task_tools"

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            model_augmentations=(ModelAugmentation(name=self.name, apply=self._apply),)
        )

    def _apply(self, model: type[Any]) -> type[Any]:
        # Stackemic calls this for each model.
        if model.__name__ != "Task":
            return model

        def label(task: Any) -> str:
            mark = "x" if task.done else " "
            return f"[{mark}] {task.title}"

        model.label = property(label)
        return model
