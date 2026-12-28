from __future__ import annotations

import contextvars

from stackemic.plugins.auth.context import get_current_user, reset_current_user, set_current_user


def test_reset_in_a_copied_context_restores_the_previous_principal() -> None:
    outer = set_current_user("outer")
    try:
        token = set_current_user("admitted")

        def finish_in_worker_context() -> object:
            reset_current_user(token)
            return get_current_user()

        assert contextvars.copy_context().run(finish_in_worker_context) == "outer"
        assert get_current_user() == "admitted"
        reset_current_user(token)
        assert get_current_user() == "outer"
    finally:
        reset_current_user(outer)


def test_reset_in_a_copied_context_clears_a_principal_that_had_no_predecessor() -> None:
    def admit_and_finish() -> object:
        token = set_current_user("admitted")
        return contextvars.copy_context().run(
            lambda: (reset_current_user(token), get_current_user())[1]
        )

    assert contextvars.copy_context().run(admit_and_finish) is None
