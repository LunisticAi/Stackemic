from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tools.check_release_tag import LiveTagError, validate_live_tag


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ("git", *args),
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def test_live_tag_validation_fetches_remote_and_requires_exact_head(
    tmp_path: Path,
) -> None:
    remote = tmp_path / "remote.git"
    subprocess.run(("git", "init", "--bare", remote), check=True, capture_output=True)
    checkout = tmp_path / "checkout"
    subprocess.run(("git", "clone", remote, checkout), check=True, capture_output=True)
    _git(checkout, "config", "user.email", "release@example.test")
    _git(checkout, "config", "user.name", "Release Test")
    (checkout / "release.txt").write_text("release\n", encoding="utf-8")
    _git(checkout, "add", "release.txt")
    _git(checkout, "commit", "-m", "release")
    commit = _git(checkout, "rev-parse", "HEAD")
    _git(checkout, "tag", "v1.2.3")
    _git(checkout, "push", "origin", "HEAD", "refs/tags/v1.2.3")

    assert (
        validate_live_tag(
            tag="v1.2.3",
            commit=commit,
            cwd=checkout,
            require_head=True,
        )
        == commit
    )

    with pytest.raises(LiveTagError, match="does not match"):
        validate_live_tag(
            tag="v1.2.3",
            commit="b" * 40,
            cwd=checkout,
            require_head=False,
        )


@pytest.mark.parametrize("tag", ["1.2.3", "v1.2", "v1.2.3-beta", "vlatest"])
def test_live_tag_validation_rejects_noncanonical_release_tags(
    tmp_path: Path,
    tag: str,
) -> None:
    with pytest.raises(LiveTagError, match="invalid release tag"):
        validate_live_tag(
            tag=tag,
            commit="a" * 40,
            cwd=tmp_path,
            require_head=False,
        )
