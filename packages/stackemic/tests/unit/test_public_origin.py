from __future__ import annotations

import pytest
from stackemic.runtime.http.public_origin import (
    normalize_allowed_hosts,
    normalize_public_origin,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("https://Shop.Example.COM/", "https://shop.example.com"),
        ("https://shop.example.com:443", "https://shop.example.com"),
        ("https://shop.example.com:8443", "https://shop.example.com:8443"),
        ("http://localhost:8000", "http://localhost:8000"),
        ("http://127.0.0.1:80/", "http://127.0.0.1"),
        ("http://[::1]:8000", "http://[::1]:8000"),
    ],
)
def test_public_origin_is_normalized(value, expected) -> None:
    assert normalize_public_origin(value) == expected


@pytest.mark.parametrize(
    "value",
    [
        "http://shop.example.com",
        "https://shop.example.com/api",
        "https://shop.example.com?x=1",
        "https://shop.example.com?",
        "https://shop.example.com#top",
        "https://user@shop.example.com",
        "https://",
        "https://*.example.com",
        "https://shop.example.com:abc",
        "shop.example.com",
        "ftp://shop.example.com",
        "",
        8000,
    ],
)
def test_an_unsafe_public_origin_is_refused(value) -> None:
    with pytest.raises(ValueError, match="public_origin"):
        normalize_public_origin(value)


def test_allowed_hosts_are_normalized() -> None:
    assert normalize_allowed_hosts(["API.Example.com", "*.internal", "*"]) == (
        "api.example.com",
        "*.internal",
        "*",
    )
    assert normalize_allowed_hosts(()) == ()


@pytest.mark.parametrize("value", ["api.example.com", ["https://api.example.com"], [""], [1]])
def test_an_unsafe_allowed_host_is_refused(value) -> None:
    with pytest.raises(ValueError, match="allowed_hosts"):
        normalize_allowed_hosts(value)
