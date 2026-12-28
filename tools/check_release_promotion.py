from __future__ import annotations

import argparse
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

_TAG_PATTERN = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
_REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class ReleasePromotionError(RuntimeError):
    pass


def _version(tag: str) -> tuple[int, int, int]:
    match = _TAG_PATTERN.fullmatch(tag)
    if match is None:
        raise ReleasePromotionError(f"invalid release tag: {tag}")
    major, minor, patch = match.groups()
    return int(major), int(minor), int(patch)


def require_monotonic_promotion(candidate_tag: str, current_tag: str | None) -> str:
    candidate = _version(candidate_tag)
    if current_tag is not None and candidate < _version(current_tag):
        raise ReleasePromotionError(
            f"release {candidate_tag} is older than current latest {current_tag}"
        )
    return candidate_tag


def current_latest_release_tag(repository: str, token: str) -> str | None:
    if _REPOSITORY_PATTERN.fullmatch(repository) is None:
        raise ReleasePromotionError(f"invalid GitHub repository: {repository}")
    if not token:
        raise ReleasePromotionError("GH_TOKEN is required to read the current latest release")

    request = Request(
        f"https://api.github.com/repos/{repository}/releases/latest",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "stackemic-release-promotion",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except HTTPError as exc:
        exc.close()
        if exc.code == 404:
            return None
        raise ReleasePromotionError(
            f"could not read current latest release: GitHub returned HTTP {exc.code}"
        ) from exc
    except (OSError, URLError, json.JSONDecodeError) as exc:
        raise ReleasePromotionError(f"could not read current latest release: {exc}") from exc

    tag = payload.get("tag_name") if isinstance(payload, dict) else None
    if not isinstance(tag, str):
        raise ReleasePromotionError("current latest release has no tag_name")
    _version(tag)
    return tag


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Reject release promotion that would move latest to an older SemVer."
    )
    parser.add_argument("--candidate-tag", required=True)
    parser.add_argument("--repository", default=os.getenv("GITHUB_REPOSITORY"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not args.repository:
        print("GITHUB_REPOSITORY is required", file=sys.stderr)
        return 1
    try:
        current_tag = current_latest_release_tag(
            args.repository,
            os.getenv("GH_TOKEN", ""),
        )
        require_monotonic_promotion(args.candidate_tag, current_tag)
    except ReleasePromotionError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"promotion allowed: candidate={args.candidate_tag} current={current_tag or 'none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
