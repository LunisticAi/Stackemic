from __future__ import annotations

from collections.abc import Iterator

import pytest

from .network_loop_guard import no_loop_checkouts


@pytest.fixture(autouse=True)
def _network_code_never_checks_out_on_the_event_loop() -> Iterator[None]:
    """Fail a test in which network code checked out a pooled connection on its event loop."""

    with no_loop_checkouts() as found:
        yield
    if found:
        sites = sorted({entry.splitlines()[0] for entry in found})
        pytest.fail(
            f"network code checked out a pooled connection on the event loop "
            f"{len(found)} time(s), at: {', '.join(sites)}\n\nfirst stack:\n{found[0]}",
            pytrace=False,
        )
