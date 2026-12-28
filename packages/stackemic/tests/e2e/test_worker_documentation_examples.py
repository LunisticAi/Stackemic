"""The applications of the "Worker pools" page do what the page says."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from ._worker_server import WAIT_SECONDS, WorkerServer, served

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals"),
]

_PAGE = Path(__file__).parents[4] / "docs/user/06-capabilities/23-worker-pools.md"


class _Server(WorkerServer):
    def __init__(self, directory: Path, files: dict[str, str], ready_path: str) -> None:
        self.ready_path = ready_path
        super().__init__(directory, files["app.py"], files["workers.py"])


def _examples() -> list[tuple[dict[str, str], str]]:
    """Return the files of each application of the page, and the output that the page shows."""

    page = _PAGE.read_text(encoding="utf-8")
    found: list[tuple[dict[str, str], str]] = []
    files: dict[str, str] = {}
    for title, body in re.findall(r'```(?:python title="([\w.]+)"|text)\n(.*?)```', page, re.S):
        if title:
            files[title] = body
        elif "call.py" in files:
            found.append((files, body))
            files = {}
    return found


@pytest.mark.parametrize(
    ("number", "ready_path"),
    [(0, "/reports/primes?limit=2"), (1, "/index_state/documents")],
    ids=["parallel calls", "shared state"],
)
def test_an_example_prints_what_the_page_shows(
    tmp_path: Path, number: int, ready_path: str
) -> None:
    files, expected = _examples()[number]
    for server in served(_Server(tmp_path, files, ready_path)):
        (tmp_path / "call.py").write_text(
            files["call.py"].replace("127.0.0.1:8000", f"127.0.0.1:{server.port}"),
            encoding="utf-8",
        )
        done = subprocess.run(
            [sys.executable, "call.py"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=WAIT_SECONDS,
            check=False,
        )
        assert done.returncode == 0, done.stderr + server.output()

    def without_time(output: str) -> str:
        return re.sub(r"seconds: [\d.]+", "seconds", output)

    assert without_time(done.stdout) == without_time(expected)
