"""Check that each action pin of the workflows exists on GitHub."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r"^\s*(?:- )?uses: ([^/@\s.]+/[^/@\s]+)(?:/[^@\s]+)?@(\S+)", re.MULTILINE)
MISSING = {404, 422}


def pins(root: Path) -> dict[str, set[str]]:
    """Return the pinned refs of each action repository."""

    found: dict[str, set[str]] = {}
    for path in sorted((root / ".github").rglob("*.yml")):
        for repository, ref in PIN.findall(path.read_text(encoding="utf-8")):
            found.setdefault(repository, set()).add(ref)
    return found


def commit_status(repository: str, ref: str) -> int:
    """Return the HTTP status that GitHub gives for one commit."""

    headers = {"Accept": "application/vnd.github+json", "User-Agent": "check-action-pins"}
    if token := os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    request = Request(f"https://api.github.com/repos/{repository}/commits/{ref}", headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            return int(response.status)
    except HTTPError as error:
        error.close()
        return error.code


def main(root: Path = ROOT, fetch: Callable[[str, str], int] = commit_status) -> int:
    found = pins(root)
    if not found:
        print("No action pin found in .github.", file=sys.stderr)
        return 1

    failures = []
    for repository, refs in sorted(found.items()):
        for ref in sorted(refs):
            try:
                status = fetch(repository, ref)
            except (URLError, TimeoutError) as error:
                failures.append(f"Cannot check {repository}@{ref}: {error}")
                continue
            if status in MISSING:
                failures.append(f"Pin does not exist on GitHub: {repository}@{ref}")
            elif status != 200:
                failures.append(f"Cannot check {repository}@{ref}: GitHub returned {status}")
    for failure in failures:
        print(failure, file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
