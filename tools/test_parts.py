"""Split the test suite into parts that separate machines run at the same time."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from tools.test_lanes import lane_for_test_path


def parse_part(value: str) -> tuple[int, int]:
    """Read ``2/6`` as part 2 of 6."""

    match = re.fullmatch(r"([1-9]\d*)/([1-9]\d*)", value)
    if match is None or int(match[1]) > int(match[2]):
        raise ValueError(f"'{value}' is not a part such as 2/6")
    return int(match[1]), int(match[2])


def files_of_part(paths: Iterable[Path], part: int, count: int) -> set[Path]:
    """Return the files of one part. A file stays whole, so its shared fixtures run once.

    Neighbours in one lane test the same subject and take a similar time, so each part
    receives every ``count``-th file.
    """

    ordered = sorted(set(paths), key=lambda path: (lane_for_test_path(path), str(path)))
    return set(ordered[part - 1 :: count])


__all__ = ["files_of_part", "parse_part"]
