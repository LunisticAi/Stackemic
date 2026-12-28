from __future__ import annotations

from stackemic import BaseModel


class Call(BaseModel):
    workspace_path: str | None

    def recent(self, workspace_path: str | None) -> str | None:
        return workspace_path
