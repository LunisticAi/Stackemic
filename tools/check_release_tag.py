from __future__ import annotations

import argparse
import re
import subprocess
from pathlib import Path
from typing import Sequence

_TAG_PATTERN = re.compile(r"^v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)$")
_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")


class LiveTagError(RuntimeError):
    pass


def _git(cwd: Path, arguments: Sequence[str]) -> str:
    try:
        result = subprocess.run(
            ("git", *arguments),
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = (
            exc.stderr.strip()
            if isinstance(exc, subprocess.CalledProcessError) and exc.stderr
            else str(exc)
        )
        raise LiveTagError(f"git {' '.join(arguments)} failed: {detail}") from exc
    return result.stdout.strip()


def validate_live_tag(
    *,
    tag: str,
    commit: str,
    cwd: Path,
    require_head: bool,
) -> str:
    """Fetch the live remote tag and require its commit to be immutable."""
    if _TAG_PATTERN.fullmatch(tag) is None:
        raise LiveTagError(f"invalid release tag: {tag}")
    if _COMMIT_PATTERN.fullmatch(commit) is None:
        raise LiveTagError(f"invalid release commit: {commit}")

    repository = cwd.resolve()
    _git(
        repository,
        (
            "fetch",
            "--force",
            "--no-tags",
            "origin",
            f"+refs/tags/{tag}:refs/tags/{tag}",
        ),
    )
    live_commit = _git(repository, ("rev-parse", f"{tag}^{{commit}}"))
    if live_commit != commit:
        raise LiveTagError(
            f"live tag {tag} does not match release commit: expected {commit}, got {live_commit}"
        )
    if require_head:
        head = _git(repository, ("rev-parse", "HEAD"))
        if head != commit:
            raise LiveTagError(
                f"checked-out HEAD does not match release commit: expected {commit}, got {head}"
            )
    return live_commit


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Verify that a release tag still targets the exact checked-out commit."
    )
    parser.add_argument("--tag", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    parser.add_argument(
        "--allow-detached-head",
        action="store_true",
        help="Do not require HEAD to equal the release commit.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    live_commit = validate_live_tag(
        tag=args.tag,
        commit=args.commit,
        cwd=args.cwd,
        require_head=not args.allow_detached_head,
    )
    print(live_commit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
