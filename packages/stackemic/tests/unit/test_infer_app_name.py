from __future__ import annotations

import pytest
from stackemic.runtime.application_service import infer_app_name


@pytest.mark.parametrize("script", ["notes", "notes.exe", "notes.EXE", "notes.Exe"])
def test_the_app_name_has_no_windows_program_suffix(script: str) -> None:
    """Windows finds a program through ``PATHEXT``, whose suffixes are in uppercase."""
    assert infer_app_name(f"/venv/Scripts/{script}") == "notes"


def test_the_interface_suffix_follows_the_program_suffix() -> None:
    assert infer_app_name("/venv/Scripts/notes-mcp.EXE", suffixes=("-mcp",)) == "notes"
