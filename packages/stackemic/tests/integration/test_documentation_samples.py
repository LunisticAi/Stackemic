"""Every complete application in the documentation must start."""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
LANES = 4
PAGES = ("README.md", "docs/user/**/*.md", "packages/**/README.md")
FENCE = re.compile(r"```python[^\n]*\n(.*?)```", re.DOTALL)
APPLICATION = re.compile(r"^\w+ = Stackemic\(", re.MULTILINE)
CORE_IMPORT = re.compile(r"^from stackemic import", re.MULTILINE)
# A sample may use a class or a file of the reader. It must not fail in any other way.
READER_CODE = re.compile(
    r"^(NameError: name '\w+' is not defined"
    r"|ModuleNotFoundError: No module named '(?!stackemic)\w+'"
    r"|ImportError: attempted relative import)"
)


def _samples() -> list[tuple[str, str]]:
    listed = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", *(f":(glob){page}" for page in PAGES)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    samples = []
    for name in sorted(set(listed)):
        text = (ROOT / name).read_text(encoding="utf-8") if name.endswith(".md") else ""
        for match in FENCE.finditer(text):
            code = match.group(1)
            if APPLICATION.search(code) and CORE_IMPORT.search(code):
                line = text[: match.start()].count("\n") + 1
                samples.append((f"{name}:{line}", code))
    return samples


def _start(code: str, folder: Path) -> int:
    """Run one sample in a fork of this process, which has already imported Stackemic."""
    child = os.fork()
    if child:
        return child
    os.chdir(folder)
    os.environ["STACKEMIC_HOME"] = str(folder / "home")
    try:
        # Not app.py: a later sample of a page imports the app.py of the reader.
        (folder / "sample.py").write_text(code, encoding="utf-8")
        sys.path.insert(0, str(folder))
        importlib.import_module("sample")
    except BaseException as error:
        (folder / "error").write_text(f"{type(error).__name__}: {error}", encoding="utf-8")
        os._exit(1)
    os._exit(0)


def _main(root: Path) -> None:
    import stackemic.runtime.stackemic  # noqa: F401 - each fork then starts quickly

    samples = _samples()
    running: dict[int, tuple[str, Path]] = {}
    failures: list[str] = []

    def finish_one() -> None:
        child, status = os.wait()
        place, folder = running.pop(child)
        if status:
            report = folder / "error"
            error = report.read_text(encoding="utf-8") if report.exists() else f"status {status}"
            if not READER_CODE.match(error):
                failures.append(f"{place}: {error}")

    for index, (place, code) in enumerate(samples):
        if len(running) == LANES:
            finish_one()
        folder = root / str(index)
        folder.mkdir()
        running[_start(code, folder)] = (place, folder)
    while running:
        finish_one()
    print(json.dumps({"samples": len(samples), "failures": sorted(failures)}))


@pytest.mark.skipif(not hasattr(os, "fork"), reason="the samples run in forks")
def test_every_complete_sample_starts(tmp_path: Path) -> None:
    done = subprocess.run(
        [sys.executable, __file__, str(tmp_path)],
        env={**os.environ, "AUTH_SECRET": "a-secret-for-tests-of-32-bytes-or-more"},
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    result = json.loads(done.stdout.splitlines()[-1])

    assert result["samples"] > 80
    assert result["failures"] == []


if __name__ == "__main__":
    _main(Path(sys.argv[1]))
