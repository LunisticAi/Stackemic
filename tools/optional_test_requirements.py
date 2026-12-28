"""Decide whether a test that needs an optional service or package skips or fails.

`make test` and the CI lanes that provide every optional service set
`STACKEMIC_REQUIRE_OPTIONAL_TESTS=1`. There, a missing service or package fails
the test, so required coverage can never turn into a silent skip.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import NoReturn

import pytest

REQUIRE_OPTIONAL_TESTS_ENV = "STACKEMIC_REQUIRE_OPTIONAL_TESTS"


def optional_tests_required() -> bool:
    """Return whether this run must execute every optional-service test."""

    return os.environ.get(REQUIRE_OPTIONAL_TESTS_ENV) == "1"


def require_or_skip(reason: str) -> NoReturn:
    """Skip the current test, or fail it when optional tests are required."""

    if optional_tests_required():
        pytest.fail(f"{reason} ({REQUIRE_OPTIONAL_TESTS_ENV}=1 requires this test)", pytrace=False)
    # The same exception that pytest.skip(reason) raises, written as a raise for type checkers.
    raise pytest.skip.Exception(reason)


def built_client_file(path: Path) -> Path:
    """Return one file of a built JavaScript client, or skip when this checkout has no build."""

    resolved = path.resolve()
    if not resolved.is_file():
        require_or_skip(
            f"{resolved} is not built: run `make ensure-typescript-install ensure-typescript-build`"
        )
    return resolved
