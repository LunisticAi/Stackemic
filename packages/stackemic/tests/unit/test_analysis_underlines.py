"""The underline of a problem covers the token that is wrong, as the diagnostics page says."""

from __future__ import annotations

from pathlib import Path

import pytest
from stackemic.tooling.analysis.project import AnalyzerConfig, ProjectAnalyzer

_HEADER = "from stackemic import BaseModel, Constellation, Stack\n"
_NOTE = "class Note(BaseModel):\n    pass\n"
_PLUGIN = """class AuditPlugin:
    level: str
"""
_WATCH = """from stackemic import Folder, watch
class Files(Stack(BaseModel)):
    @watch({folder})
    def changed(self, event):
        pass
"""


def _underlined(tmp_path: Path, source: str, code: str) -> list[str]:
    path = tmp_path / "app.py"
    path.write_text(source, encoding="utf-8")
    result = ProjectAnalyzer(AnalyzerConfig(project_root=tmp_path)).analyze_file(path)
    lines = source.encode("utf-8").split(b"\n")
    found = []
    for item in result.diagnostics:
        if item.code == code:
            assert item.range.start_line == item.range.end_line
            line = lines[item.range.start_line - 1]
            found.append(line[item.range.start_col : item.range.end_col].decode("utf-8"))
    return found


@pytest.mark.parametrize(
    ("code", "source", "token"),
    [
        (
            "STACKEMIC_STACK_PRIMARY_INVALID",
            _HEADER
            + "class Versions(Constellation):\n    pass\nclass Notes(Stack(Versions)):\n    pass\n",
            "Versions",
        ),
        ("STACKEMIC_STACK_PRIMARY_INVALID", _HEADER + 'Notes = Stack("notes")\n', '"notes"'),
        (
            "STACKEMIC_STACK_PLUGIN_INVALID",
            _HEADER + _NOTE + 'Notes = Stack(Note, plugins=["timestamps"])\n',
            '"timestamps"',
        ),
        (
            "STACKEMIC_LEGACY_MODEL_PLUGINS_REMOVED",
            _HEADER + _NOTE + "Notes = Stack(Note, model_plugins=[])\n",
            "model_plugins",
        ),
        (
            "STACKEMIC_LEGACY_MODEL_PLUGINS_REMOVED",
            _HEADER + "class Note(BaseModel):\n    __model_plugins__ = ()\n",
            "__model_plugins__",
        ),
        (
            "STACKEMIC_ENUM_FIELD_UNKNOWN",
            _HEADER + 'class Note(BaseModel):\n    __enums__ = {"missing": "Kind"}\n',
            "__enums__",
        ),
        (
            "STACKEMIC_PLUGIN_OPTION_UNKNOWN",
            _HEADER
            + _PLUGIN
            + _NOTE
            + 'Notes = Stack(Note, plugins=[AuditPlugin(level="info", colour=True)])\n',
            "colour",
        ),
        (
            "STACKEMIC_CONSTELLATION_TEMPLATE_UNKNOWN",
            _HEADER + 'class Versions(Constellation):\n    __tablename__ = "é_{owner}_versions"\n',
            "{owner}",
        ),
        (
            "STACKEMIC_WATCH_FOLDER_PATH",
            _HEADER + _WATCH.format(folder='Folder("../projects", location="data")'),
            '"../projects"',
        ),
        (
            "STACKEMIC_WATCH_FOLDER_GLOB",
            _HEADER
            + _WATCH.format(
                folder='Folder("projects", include=("*.py", "[**/*.json"), exclude="*.md")'
            ),
            '"[**/*.json"',
        ),
        ("STACKEMIC_PARSE_ERROR", 'é = "é" $ 1\n', "$"),
        ("STACKEMIC_PARSE_ERROR", "class Item(Stack(BaseModel):\n    pass\n", ":"),
        ("STACKEMIC_PARSE_ERROR", "def broken()", ")"),
    ],
)
def test_underline_covers_the_wrong_token(
    tmp_path: Path, code: str, source: str, token: str
) -> None:
    assert _underlined(tmp_path, source, code) == [token]
