"""Paths that a patch reads or writes."""

from __future__ import annotations

import re

# A line of file content starts with a space, "+", "-", or a backslash, so it never matches.
_MOVED_FROM = re.compile(rb"(?:rename|copy) (?:from|to) (.*?)\r?")
_C_ESCAPES = {b"a": 7, b"b": 8, b"t": 9, b"n": 10, b"v": 11, b"f": 12, b"r": 13}


def written_paths(numstat: str) -> list[str]:
    """The file that each part of a patch writes, from ``git apply --numstat -z``."""
    return [entry.split("\t", 2)[2] for entry in numstat.split("\x00") if entry]


def moved_paths(patch: bytes) -> list[str]:
    """Both paths of each rename and copy. ``--numstat`` leaves out the source."""
    matches = (_MOVED_FROM.fullmatch(line) for line in patch.split(b"\n"))
    return [_unquote(match.group(1)) for match in matches if match]


def _unquote(raw: bytes) -> str:
    """Decode a path as Git writes it in patch headers: plain, or quoted as in C."""
    if not (raw.startswith(b'"') and raw.endswith(b'"') and len(raw) >= 2):
        return raw.decode("utf-8", errors="surrogateescape")
    body = raw[1:-1]
    out = bytearray()
    index = 0
    while index < len(body):
        escape = body[index + 1 : index + 2]
        if body[index : index + 1] != b"\\" or not escape:
            out += body[index : index + 1]
            index += 1
        elif escape in _C_ESCAPES:
            out.append(_C_ESCAPES[escape])
            index += 2
        elif escape.isdigit() and index + 3 < len(body):
            out.append(int(body[index + 1 : index + 4], 8) & 0xFF)
            index += 4
        else:
            out += escape
            index += 2
    return out.decode("utf-8", errors="surrogateescape")


__all__ = ["moved_paths", "written_paths"]
