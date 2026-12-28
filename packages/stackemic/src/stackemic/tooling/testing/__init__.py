"""Testing utilities exposed by Stackemic.

This module provides testing utilities including:
- Isolated runtime client (StackemicTestClient)
- Isolated installed-application runtime home (isolated_application_runtime)
- SSE testing helpers (stream_sse, assert_sse_contains)
- Instance naming (unique_instance_name)
- Alembic schema helpers (testing_database_for, write_initial_revision)
"""

from .helpers import (
    StackemicTestClient,
    assert_sse_contains,
    isolated_application_runtime,
    stream_sse,
    testing_database_for,
    unique_instance_name,
    write_initial_revision,
)

__all__ = [
    # Runtime client
    "StackemicTestClient",
    "isolated_application_runtime",
    # SSE testing helpers
    "stream_sse",
    "assert_sse_contains",
    # Test data/runtime helpers
    "unique_instance_name",
    "testing_database_for",
    "write_initial_revision",
]
