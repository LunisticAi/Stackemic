from __future__ import annotations

from stackemic.plugins.auth import Auth


def test_package_exposes_target_class() -> None:
    assert Auth.__name__ == "Auth"
