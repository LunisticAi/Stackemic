"""Replay the first Python example of the files documentation page."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
from stackemic.runtime.boot.app.lifespan import build_lifespan_context

ROOT = Path(__file__).resolve().parents[4]
PAGE = ROOT / ".docsdoc/templates/user/06-capabilities/16-files.mdx"
pytestmark = pytest.mark.integration


def _first_python_block(source: str) -> str:
    match = re.search(r"(?ms)^```python[^\n]*\n(.*?)^```$", source)
    assert match is not None, "The files page has no python example"
    return match.group(1)


async def test_first_files_example_writes_a_file_through_an_endpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    example = _first_python_block(PAGE.read_text(encoding="utf-8"))
    assert "self.files.write(" in example
    monkeypatch.setenv("STACKEMIC_FILES_ROOT", str(tmp_path / "files"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "files-doc-example"\nversion = "0.0.0"\n', encoding="utf-8"
    )
    module_path = tmp_path / "files_doc_app.py"
    module_path.write_text(example, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("files_doc_app", module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "files_doc_app", module)
    spec.loader.exec_module(module)

    api = module.api
    async with build_lifespan_context(api)(api.app):
        result = await api.astack(module.Report).save(name="monthly", body="total: 42")
        downloaded = await api.astack(module.Report).download(name="monthly")

    assert result["path"] == "reports/monthly.txt"
    assert result["size"] == len("total: 42")
    stored = tmp_path / "files" / "data" / "reports" / "monthly.txt"
    assert stored.read_text(encoding="utf-8") == "total: 42"
    assert await api.files.read("data", "reports/monthly.txt") == b"total: 42"
    assert Path(downloaded.path).resolve() == stored.resolve()
