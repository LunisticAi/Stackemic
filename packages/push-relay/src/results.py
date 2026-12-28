"""The answer of one upstream delivery, in the terms of the relay contract."""

from __future__ import annotations

import re
from dataclasses import dataclass

import httpx

DEFAULT_RETRY_SECONDS = 30


@dataclass(frozen=True)
class Result:
    status: int
    reason: str | None = None
    detail: str | None = None
    retry_after: int | None = None
    upstream: int | None = None

    def body(self) -> dict[str, str]:
        if self.reason is None:
            return {}
        out = {"reason": self.reason}
        if self.detail is not None:
            out["detail"] = self.detail
        return out


ACCEPTED = Result(202)
GONE = Result(410, reason="gone")


def invalid(detail: str, upstream: int | None = None) -> Result:
    return Result(400, reason="invalid", detail=detail, upstream=upstream)


def retry_after_of(response: httpx.Response) -> int:
    value = response.headers.get("retry-after", "").strip()
    return int(value) if re.fullmatch(r"[0-9]{1,9}", value) else DEFAULT_RETRY_SECONDS


def unavailable(response: httpx.Response | None = None) -> Result:
    after = DEFAULT_RETRY_SECONDS if response is None else retry_after_of(response)
    return Result(
        503,
        retry_after=after,
        upstream=None if response is None else response.status_code,
    )
