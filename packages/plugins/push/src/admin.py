"""Admin routes of the push application. They stay on the node; the network never calls them."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
from sqlalchemy import func, select
from stackemic import GET, POST, BaseModel, Session, Stack
from stackemic.errors import PermissionDeniedError, ValidationError

from . import http
from .constants import PUSH_ADMIN
from .crypto import generate_vapid
from .models import PushRegistration, PushSetting

CREDENTIAL_MAX = 4096


def _require_admin(stack: Any) -> None:
    if not stack.network.is_admin:
        raise PermissionDeniedError("only the network admin changes push settings")


def _store(setting_id: str, value: dict[str, Any]) -> None:
    row = Session.get(PushSetting, setting_id)
    if row is None:
        row = PushSetting(id=setting_id)  # type: ignore[call-arg]
        Session.add(row)
    row.value = json.dumps(value)
    row.updated_at = time.time()


class PushAdmin(Stack(BaseModel)):  # type: ignore[misc]
    @POST(permissions=[PUSH_ADMIN])
    def configure_relay(self, url: str, credential: str, webpush: bool = False) -> dict[str, Any]:
        """Set the relay of the network. The answer never holds the credential."""

        _require_admin(self)
        if not url.startswith("https://"):
            raise ValidationError("the relay URL must start with https://")
        if not 1 <= len(credential) <= CREDENTIAL_MAX:
            raise ValidationError(f"the relay credential has 1 to {CREDENTIAL_MAX} characters")
        _store("relay", {"url": url, "credential": credential, "webpush": webpush})
        return {"url": url, "webpush": webpush}

    @POST(permissions=[PUSH_ADMIN])
    def rotate_vapid(self, subject: str) -> dict[str, Any]:
        """Make a new VAPID pair. Every webpush registration ends: the apps register again."""

        _require_admin(self)
        if not (subject.startswith("mailto:") or subject.startswith("https://")):
            raise ValidationError("the VAPID subject must start with mailto: or https://")
        public, private = generate_vapid()
        _store("vapid", {"public": public, "private": private, "subject": subject})
        registrations = Session.query(PushRegistration).filter_by(platform="webpush").all()
        for registration in registrations:
            Session.delete(registration)
        return {"public_key": public, "removed_registrations": len(registrations)}

    @GET(permissions=[PUSH_ADMIN])
    async def status(self) -> dict[str, Any]:
        """The checks of the push application: relay, VAPID and registrations."""

        _require_admin(self)
        counts = dict(
            Session.execute(
                select(PushRegistration.platform, func.count()).group_by(PushRegistration.platform)
            ).all()
        )
        relay_row = Session.get(PushSetting, "relay")
        vapid_row = Session.get(PushSetting, "vapid")
        relay = None if relay_row is None else json.loads(relay_row.value)
        needed = bool(counts.get("apns") or counts.get("fcm"))
        healthy: bool | None = None
        if relay is not None:
            try:
                response = await http.get(relay["url"].rstrip("/") + "/v1/health", timeout=5)
                healthy = response.status_code == 200
            except httpx.HTTPError:
                healthy = False
        return {
            "push.relay": {"needed": needed, "configured": relay is not None, "healthy": healthy},
            "push.vapid": {"configured": vapid_row is not None},
            "push.registrations": {
                platform: int(counts.get(platform, 0)) for platform in ("apns", "fcm", "webpush")
            },
        }
