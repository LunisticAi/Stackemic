"""Small immutable case-insensitive header mapping shared by transports."""

from __future__ import annotations

from collections.abc import Iterator, Mapping


class CaseInsensitiveHeaders(Mapping[str, str]):
    def __init__(self, headers: Mapping[str, str] | None = None) -> None:
        self._headers = {
            str(name).lower(): str(value) for name, value in dict(headers or {}).items()
        }

    def __getitem__(self, name: str) -> str:
        return self._headers[str(name).lower()]

    def __iter__(self) -> Iterator[str]:
        return iter(self._headers)

    def __len__(self) -> int:
        return len(self._headers)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(<redacted>)"


__all__ = ["CaseInsensitiveHeaders"]
