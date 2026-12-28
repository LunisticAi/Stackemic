"""Optional attribution in commit messages."""

from __future__ import annotations

import re
from dataclasses import dataclass

_TRAILER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*: .*")


@dataclass(frozen=True)
class CommitAttribution:
    """Text that says who or what helped with a commit. Nothing is added by default."""

    notice: str | None = None
    """One line before the trailers, such as ``Generated with Example``."""
    co_author: str | None = None
    """A name and an address, such as ``Example <noreply@example.com>``."""

    def __post_init__(self) -> None:
        for name in ("notice", "co_author"):
            value = getattr(self, name)
            if value is not None and (not value.strip() or "\n" in value):
                raise ValueError(f"CommitAttribution {name} must be one line of text.")

    def apply(self, message: str) -> str:
        """Add the missing lines. Applying it twice gives the same message.

        The notice goes before the trailers of the message and the co-author joins them, so Git
        still reads each trailer.
        """
        lines = message.rstrip().splitlines()
        present = {line.strip() for line in lines}
        notice = self.notice.strip() if self.notice else None
        trailer = f"Co-authored-by: {self.co_author.strip()}" if self.co_author else None
        if notice in present:
            notice = None
        if trailer in present:
            trailer = None
        if notice is None and trailer is None:
            return message
        body, trailers = _split_trailers(lines)
        if notice is not None:
            body = [*body, "", notice]
        if trailer is not None:
            trailers = [*trailers, trailer]
        return "\n".join([*body, "", *trailers] if trailers else body)


def _split_trailers(lines: list[str]) -> tuple[list[str], list[str]]:
    """Split off the last paragraph when each of its lines is a ``Key: value`` trailer.

    The first paragraph is the subject and never a block of trailers.
    """
    last_blank = max((index for index, line in enumerate(lines) if not line.strip()), default=-1)
    paragraph = lines[last_blank + 1 :]
    if last_blank < 0 or not all(_TRAILER.fullmatch(line.strip()) for line in paragraph):
        return lines, []
    body = lines[:last_blank]
    while body and not body[-1].strip():
        body.pop()
    return body, [line.strip() for line in paragraph]


__all__ = ["CommitAttribution"]
