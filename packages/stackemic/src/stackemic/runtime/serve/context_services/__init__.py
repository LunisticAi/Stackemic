from stackemic.core.context.services import register_endpoint_context_service_accessors

from .audit import *  # noqa: F403
from .audit import get_current_audit_api
from .events import *  # noqa: F403
from .events import get_current_events_api
from .transactions import *  # noqa: F403

register_endpoint_context_service_accessors(
    events=get_current_events_api,
    audit=get_current_audit_api,
)
