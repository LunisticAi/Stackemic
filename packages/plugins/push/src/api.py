"""The push stack: peer routes that register light members, and private send methods."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import delete
from stackemic import GET, POST, BaseModel, Session, Stack, job
from stackemic.errors import PermissionDeniedError, ValidationError
from stackemic.mesh import PeerPrincipal

from .constants import PUSH_REGISTER
from .crypto import (
    HEADER_LENGTH,
    RECORD_SIZE,
    TAG_AND_DELIMITER,
    b64url,
    encrypt_record,
    plaintext_envelope,
    unb64url,
    validate_keys,
)
from .errors import PushPayloadTooLarge
from .limits import COLLAPSE_KEY, TTL_MAX, check_size, limit_for
from .models import PushRegistration, PushSend, PushSetting
from .transports import PushMessage, transport_for

logger = logging.getLogger("stackemic.plugins.push")

WEBPUSH_ENDPOINT_MAX = 2048
TOKEN_MAX = 4096
LABEL_MAX = 128
CLEAR_TTL_SECONDS = 86400


@dataclass(frozen=True)
class PushSkip:
    """A target that got no message, and why."""

    node_id: str
    reason: Literal["not_registered", "not_eligible", "duplicate"]


@dataclass(frozen=True)
class PushReceipt:
    """The result of one send: the targets with a job, and the targets that were skipped."""

    enqueued: tuple[str, ...]
    skipped: tuple[PushSkip, ...]


def _is_eligible(stack: Any, row: PushRegistration) -> tuple[bool, str]:
    """Whether the stored member certificate of the row still allows push, and its state."""

    status = stack.network.member_status(row.certificate)
    eligible = (
        status.state == "valid"
        and status.node_id == row.id
        and PUSH_REGISTER in status.permissions
        and status.tenant is None
    )
    return eligible, status.state


def _digest(text: str, size: int = 12) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:size]


def _peer(stack: Any) -> PeerPrincipal:
    """The calling member of a peer route; a caller that is not a peer is refused."""

    principal = stack.current_user
    if not isinstance(principal, PeerPrincipal) or principal.certificate is None:
        raise PermissionDeniedError("Push routes take peer calls only")
    if principal.tenant is not None:
        raise PermissionDeniedError("push does not serve tenants")
    return principal


def _require_data(stack: Any) -> None:
    if not stack.network.holds_data:
        raise PermissionDeniedError("this node holds no replicated data")


def _validate_registration(
    platform: str, endpoint: str, p256dh: str, auth: str, label: str
) -> None:
    size = len(endpoint.encode("utf-8"))
    if platform == "webpush":
        if not endpoint.startswith("https://"):
            raise ValidationError("a webpush endpoint must start with https://")
        if size > WEBPUSH_ENDPOINT_MAX:
            raise ValidationError(f"a webpush endpoint has at most {WEBPUSH_ENDPOINT_MAX} bytes")
    elif platform in ("apns", "fcm"):
        if not endpoint or size > TOKEN_MAX:
            raise ValidationError(f"a {platform} token has 1 to {TOKEN_MAX} bytes")
    else:
        raise ValidationError("platform must be apns, fcm or webpush")
    try:
        validate_keys(p256dh, auth)
    except ValueError as error:
        raise ValidationError(str(error)) from error
    if len(label) > LABEL_MAX:
        raise ValidationError(f"label has at most {LABEL_MAX} characters")


def _check_send(
    collapse_key: str, idempotency_key: str, ttl_seconds: int, priority: str, targets: Any
) -> None:
    if not isinstance(collapse_key, str) or not COLLAPSE_KEY.fullmatch(collapse_key):
        raise ValidationError("collapse_key must match [A-Za-z0-9._-]{1,64}")
    if not isinstance(ttl_seconds, int) or isinstance(ttl_seconds, bool):
        raise ValidationError("ttl_seconds must be an integer")
    if not 0 <= ttl_seconds <= TTL_MAX:
        raise ValidationError(f"ttl_seconds must be between 0 and {TTL_MAX}")
    if priority not in ("normal", "high"):
        raise ValidationError("priority must be normal or high")
    if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 255:
        raise ValidationError("idempotency_key must have 1 to 255 characters")
    if targets != "all" and not (
        isinstance(targets, (list, tuple)) and all(isinstance(item, str) for item in targets)
    ):
        raise ValidationError('targets must be "all" or a list of node IDs')


def _enqueue(
    stack: Any,
    kind: str,
    targets: Any,
    payload: Any,
    collapse_key: str,
    idempotency_key: str,
    ttl_seconds: int,
    priority: str,
) -> PushReceipt:
    _require_data(stack)
    now = time.time()
    skipped: list[PushSkip] = []
    candidates: list[PushRegistration] = []
    if targets == "all":
        candidates = list(Session.query(PushRegistration).all())
    else:
        for node_id in dict.fromkeys(targets):
            row = Session.get(PushRegistration, node_id)
            if row is None:
                skipped.append(PushSkip(node_id, "not_registered"))
            else:
                candidates.append(row)
    rows: list[PushRegistration] = []
    for row in candidates:
        eligible, state = _is_eligible(stack, row)
        if eligible:
            rows.append(row)
            continue
        skipped.append(PushSkip(row.id, "not_eligible"))
        if state in ("revoked", "invalid"):
            Session.delete(row)
    plaintext = plaintext_envelope(kind, collapse_key, payload)
    prepared = []
    for row in rows:
        if len(plaintext) + TAG_AND_DELIMITER > RECORD_SIZE:
            raise PushPayloadTooLarge(
                row.platform,
                HEADER_LENGTH + len(plaintext) + TAG_AND_DELIMITER,
                limit_for(row.platform),
            )
        record = encrypt_record(plaintext, row.p256dh, row.auth)
        check_size(row.platform, record)
        prepared.append((row, record))
    enqueued: list[str] = []
    for row, record in prepared:
        key = hashlib.sha256(f"{idempotency_key}|{row.id}|{kind}".encode()).hexdigest()
        seen = Session.get(PushSend, key)
        if seen is not None and seen.expires_at > now:
            skipped.append(PushSkip(row.id, "duplicate"))
            continue
        if seen is None:
            Session.add(
                PushSend(id=key, expires_at=now + max(ttl_seconds, 60))  # type: ignore[call-arg]
            )
        else:
            seen.expires_at = now + max(ttl_seconds, 60)
        stack.jobs.enqueue(
            Push.deliver,
            {
                "node_id": row.id,
                "endpoint_sha": hashlib.sha256(row.endpoint.encode()).hexdigest(),
                "record": b64url(record),
                "kind": kind,
                "collapse_key": collapse_key,
                "priority": priority,
                "deadline": now + ttl_seconds,
            },
            # The send key guards duplicates; each job gets its own key, because the record is
            # encrypted again and a key reused after its window is a new send.
            idempotency_key=f"{key}:{int(now * 1000)}",
            queue="local",
        )
        enqueued.append(row.id)
    Session.execute(delete(PushSend).where(PushSend.expires_at <= now))
    return PushReceipt(tuple(enqueued), tuple(skipped))


def _read_delivery_state(
    stack: Any, node_id: str, endpoint_sha: str
) -> str | tuple[str, str, dict[str, Any]]:
    """The platform, endpoint and settings of a delivery, or the reason to stop."""

    row = Session.get(PushRegistration, node_id)
    if row is None or hashlib.sha256(row.endpoint.encode()).hexdigest() != endpoint_sha:
        return "stale"
    if not _is_eligible(stack, row)[0]:
        return "not_eligible"
    settings = {
        item.id: json.loads(item.value)
        for item in Session.query(PushSetting).all()
        if item.id in ("relay", "vapid")
    }
    return row.platform, row.endpoint, settings


class Push(Stack(BaseModel, PushRegistration, PushSetting, PushSend)):  # type: ignore[misc]
    @POST(permissions=[PUSH_REGISTER])
    def register(
        self,
        platform: Literal["apns", "fcm", "webpush"],
        endpoint: str,
        p256dh: str,
        auth: str,
        label: str = "",
    ) -> dict[str, Any]:
        principal = _peer(self)
        _require_data(self)
        _validate_registration(platform, endpoint, p256dh, auth, label)
        row = Session.get(PushRegistration, principal.node_id)
        if row is None:
            row = PushRegistration(id=principal.node_id)  # type: ignore[call-arg]
            Session.add(row)
        row.platform = platform
        row.endpoint = endpoint
        row.p256dh = p256dh
        row.auth = auth
        row.label = label
        row.certificate = principal.certificate.to_json()  # type: ignore[union-attr]
        row.registered_at = time.time()
        return {"node_id": principal.node_id, "platform": platform}

    @POST(permissions=[PUSH_REGISTER])
    def unregister(self) -> dict[str, bool]:
        principal = _peer(self)
        _require_data(self)
        row = Session.get(PushRegistration, principal.node_id)
        if row is not None:
            Session.delete(row)
        return {"removed": row is not None}

    @GET(permissions=[PUSH_REGISTER])
    def vapid_key(self) -> dict[str, str | None]:
        setting = Session.get(PushSetting, "vapid")
        return {"public_key": None if setting is None else json.loads(setting.value)["public"]}

    def send(
        self,
        targets: Any,
        payload: Any,
        *,
        collapse_key: str,
        idempotency_key: str,
        ttl_seconds: int,
        priority: str = "normal",
    ) -> PushReceipt:
        """Queue one notification for each target. The root calls it as Push.send(self, ...)."""

        _check_send(collapse_key, idempotency_key, ttl_seconds, priority, targets)
        return _enqueue(
            self, "notify", targets, payload, collapse_key, idempotency_key, ttl_seconds, priority
        )

    def clear(self, targets: Any, *, collapse_key: str, idempotency_key: str) -> PushReceipt:
        """Queue one message that removes the notification with this collapse key on each target."""

        _check_send(collapse_key, idempotency_key, CLEAR_TTL_SECONDS, "normal", targets)
        return _enqueue(
            self,
            "clear",
            targets,
            None,
            collapse_key,
            idempotency_key,
            CLEAR_TTL_SECONDS,
            "normal",
        )

    @job
    async def deliver(
        self,
        node_id: str,
        endpoint_sha: str,
        record: str,
        kind: str,
        collapse_key: str,
        priority: str,
        deadline: float,
    ) -> None:
        attempt = 0
        result = "expired"
        # A replayed boundary binds no session, so each run reads under keys of its own.
        run_id = uuid.uuid4().hex[:12]
        # After a restart the job runtime can claim this job before the node network runs.
        while not self.network.running and time.time() < deadline:
            await asyncio.sleep(0.2)
        while True:
            attempt += 1
            async with self.job.checkpoint(f"read:{run_id}:{attempt}", {"attempt": attempt}):
                state = _read_delivery_state(self, node_id, endpoint_sha)
            if isinstance(state, str):
                result = state
                break
            platform, endpoint, settings = state
            transport = transport_for(platform, settings)
            if transport is None:
                result = "no_transport"
                break
            message = PushMessage(
                platform,
                endpoint,
                unb64url(record),
                kind,
                collapse_key,
                max(0, int(deadline - time.time())),
                priority,
            )
            outcome = await transport.deliver(message)
            logger.info(
                "push attempt outcome=%s platform=%s node=%s collapse=%s attempt=%d status=%s",
                outcome.kind,
                platform,
                node_id[:12],
                _digest(collapse_key),
                attempt,
                outcome.status,
            )
            if outcome.kind in ("delivered", "failed"):
                result = outcome.kind
                break
            if outcome.kind == "gone":
                async with self.job.checkpoint("gone", {"attempt": attempt}) as checkpoint:
                    if checkpoint.apply:
                        current = Session.get(PushRegistration, node_id)
                        if current is not None and current.endpoint == endpoint:
                            Session.delete(current)
                result = "gone"
                break
            delay = outcome.after_seconds or min(2**attempt, 300)
            if time.time() + delay >= deadline:
                result = "expired"
                break
            await asyncio.sleep(delay)
        logger.info(
            "push delivery result=%s node=%s collapse=%s attempts=%d",
            result,
            node_id[:12],
            _digest(collapse_key),
            attempt,
        )
        if result == "failed":
            async with self.job.finish(
                "failed", "done", {"result": result}, {"reason": "the platform refused the message"}
            ):
                pass
        else:
            async with self.job.finish("succeeded", "done", {"result": result}):
                pass
