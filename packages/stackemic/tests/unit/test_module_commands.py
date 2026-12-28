"""The commands that take ``--module`` find a module of the current project."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from stackemic.tooling.cli import main

APP = """
from stackemic import BaseModel, Session, Stack
from stackemic.schema import Integer, Mapped, mapped_column


class CurrentFolderNote(Stack(BaseModel)):
    __tablename__ = "current_folder_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    def get(self) -> list["CurrentFolderNote"]:
        return Session.query(CurrentFolderNote).all()
"""


@pytest.mark.parametrize(
    ("command", "output"),
    [
        (["endpoints"], "ENDPOINTS.md"),
        (["freeze"], "stackemic.freeze.json"),
        (["openapi", "emit"], "openapi.json"),
        (["router", "build"], "router.cache.json"),
    ],
)
def test_module_is_found_in_the_current_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, command: list[str], output: str
) -> None:
    # A console script starts without the current folder on the import path.
    module = f"current_folder_{command[0]}"
    source = APP.replace("CurrentFolderNote", f"Note{command[0].title()}")
    (tmp_path / f"{module}.py").write_text(source.replace("current_folder_notes", module))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [entry for entry in sys.path if entry])
    monkeypatch.delitem(sys.modules, module, raising=False)

    assert not main([*command, "--module", module])
    assert (tmp_path / output).is_file()
