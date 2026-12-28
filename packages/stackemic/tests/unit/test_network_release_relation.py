"""How the release of a peer compares with the release of this node."""

from __future__ import annotations

import pytest
from stackemic.runtime.network.versions import release_relation


@pytest.mark.parametrize(
    ("own", "theirs", "expected"),
    [
        (("1.0.0", "d1"), ("1.0.0", "d1"), "same"),
        (("1.0.0", "d1"), ("1.1.0", "d2"), "newer"),
        (("1.0.0", "d1"), ("1.1.0", "d1"), "newer"),
        (("1.10.0", "d1"), ("1.9.0", "d2"), "older"),
        (("1.0.0", "d1"), ("1.0.0", "d2"), "collision"),
        ((None, "d1"), (None, "d1"), "same"),
        ((None, "d1"), (None, "d2"), "unknown"),
        (("1.0.0", "d1"), (None, "d2"), "unknown"),
        (("1.0.0", "d1"), ("not a version", "d2"), "unknown"),
        (("1.0.0", None), ("1.0.0", "d2"), "unknown"),
        (("1.0.0", "d1"), ("1.0.0", None), "unknown"),
    ],
)
def test_release_relation(own, theirs, expected) -> None:
    assert release_relation(*own, *theirs) == expected
