"""The push application factory."""

from __future__ import annotations

from typing import Any

from stackemic import NetworkContribution, Stackemic
from stackemic.access import Access

from .admin import PushAdmin
from .api import Push
from .constants import PUSH_ADMIN, PUSH_REGISTER
from .models import PushRegistration, PushSetting


def push_network() -> NetworkContribution:
    """The network declarations of the push application."""

    return NetworkContribution(
        scopes={PushRegistration: "multi_writer", PushSetting: "multi_writer"},
        admin_written=(PushSetting,),
        expose=(Push.register, Push.unregister, Push.vapid_key),
    )


def push_application(database: Any, **options: Any) -> Stackemic:
    """The push application. Merge it into a root that sets ``jobs=`` and ``network=``.

    ``options`` go to the ``Stackemic`` constructor, for example ``project_root=`` and ``mode=``.
    """

    return Stackemic(
        "push",
        stacks=[Push, PushAdmin],
        database=database,
        access=Access(permissions=(PUSH_REGISTER, PUSH_ADMIN)),
        network_contribution=push_network(),
        **options,
    )
