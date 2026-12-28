from __future__ import annotations

from typing import TextIO
from unicodedata import name as unicode_name


def _box_drawing_ascii(character: str) -> str:
    name = unicode_name(character)
    if "DIAGONAL" in name:
        if "CROSS" in name:
            return "X"
        if "UPPER RIGHT TO LOWER LEFT" in name:
            return "/"
        return "\\"
    horizontal = "HORIZONTAL" in name or "LEFT" in name or "RIGHT" in name
    vertical = "VERTICAL" in name or "UP" in name or "DOWN" in name
    if horizontal and vertical:
        return "+"
    if horizontal:
        return "-"
    if vertical:
        return "|"
    return "+"


_BOX_DRAWING_ASCII = str.maketrans(
    {codepoint: _box_drawing_ascii(chr(codepoint)) for codepoint in range(0x2500, 0x2580)}
)


def write_console_text(stream: TextIO, text: str) -> None:
    """Write text with readable fallbacks for unsupported console characters."""

    encoding = getattr(stream, "encoding", None)
    if encoding is not None:
        errors = getattr(stream, "errors", None) or "strict"
        try:
            text.encode(encoding, errors=errors)
        except UnicodeEncodeError:
            text = text.translate(_BOX_DRAWING_ASCII)
            text = text.encode(encoding, errors="backslashreplace").decode(encoding)
    stream.write(text)


__all__ = ["write_console_text"]
