"""FCM HTTP v1 with the access token of a service account."""

from __future__ import annotations

import asyncio
from typing import Any, Callable

import httpx

from .config import RelayConfig
from .results import ACCEPTED, GONE, Result, invalid, unavailable

SCOPE = "https://www.googleapis.com/auth/firebase.messaging"


class ServiceAccountToken:
    """The access token of the service account, refreshed in a worker thread."""

    def __init__(self, path: str) -> None:
        from google.oauth2 import service_account

        self._credentials = service_account.Credentials.from_service_account_file(
            path, scopes=[SCOPE]
        )

    def _refresh(self) -> str:
        from google.auth.transport.requests import Request

        if not self._credentials.valid:
            self._credentials.refresh(Request())
        return str(self._credentials.token)

    async def get(self) -> str:
        return await asyncio.to_thread(self._refresh)


class Fcm:
    def __init__(
        self,
        config: RelayConfig,
        transport_factory: Callable[[], httpx.AsyncBaseTransport | None],
        token: Any = None,
    ) -> None:
        assert config.fcm_service_account_file and config.fcm_project_id
        self._project = config.fcm_project_id
        self._token = token or ServiceAccountToken(config.fcm_service_account_file)
        self._transport_factory = transport_factory

    def message(self, request: dict[str, Any]) -> dict[str, Any]:
        return {
            "message": {
                "token": request["endpoint"],
                "data": {
                    "v": "1",
                    "c": request["record"],
                    "kind": request["kind"],
                    "tag": request["collapse_key"],
                },
                "android": {
                    "priority": "HIGH" if request["priority"] == "high" else "NORMAL",
                    "ttl": f"{int(request['ttl_seconds'])}s",
                    "collapse_key": request["collapse_key"],
                },
            }
        }

    async def send(self, request: dict[str, Any]) -> Result:
        url = f"https://fcm.googleapis.com/v1/projects/{self._project}/messages:send"
        try:
            token = await self._token.get()
            async with httpx.AsyncClient(transport=self._transport_factory(), timeout=30) as client:
                response = await client.post(
                    url, headers={"authorization": f"Bearer {token}"}, json=self.message(request)
                )
        except httpx.TransportError:
            return unavailable()
        return map_status(response)


def _error_status(response: httpx.Response) -> str:
    try:
        return str(response.json().get("error", {}).get("status", ""))
    except (ValueError, AttributeError):
        return ""


def map_status(response: httpx.Response) -> Result:
    status = response.status_code
    if status == 200:
        return ACCEPTED
    state = _error_status(response)
    if status == 404 or state == "UNREGISTERED":
        return GONE
    if status == 429 or status == 503:
        return unavailable(response)
    if status == 400:
        return invalid(state or "FCM refused the request", status)
    if status >= 500:
        return unavailable(response)
    return Result(
        502, reason="invalid", detail=state or "FCM refused the credentials", upstream=status
    )
