import subprocess
import sys


def test_import_contract() -> None:
    script = """
import sys
assert "pygls" not in sys.modules
from stackemic.tooling.analysis import ProjectAnalyzer
import stackemic_lsp.server
import stackemic_lsp.workspace
assert ProjectAnalyzer is not None
assert "pygls" not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
