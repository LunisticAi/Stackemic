"""Platform-aware conversion for local and UNC file URLs."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname


def path_from_file_url(value: str) -> Path:
    """Convert one file URL without decoding its path more than once."""

    parsed = urlsplit(value)
    if parsed.scheme != "file":
        raise ValueError("Expected a file URL.")
    url_path = parsed.path
    if parsed.netloc and parsed.netloc != "localhost":
        url_path = f"//{parsed.netloc}{url_path}"
    # POSIX paths can represent UNC authorities even though Python 3.14's
    # url2pathname rejects non-local authorities on POSIX. Windows still needs
    # its platform converter for drive letters and UNC separators.
    return Path(url2pathname(url_path) if os.name == "nt" else unquote(url_path))


__all__ = ["path_from_file_url"]
