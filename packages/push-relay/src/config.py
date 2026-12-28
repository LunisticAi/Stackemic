"""Relay settings, read from the environment."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class RelayConfig:
    credentials: tuple[str, ...] = ()
    apns_key_file: str | None = None
    apns_key_id: str | None = None
    apns_team_id: str | None = None
    apns_topic: str | None = None
    apns_production: bool = True
    fcm_service_account_file: str | None = None
    fcm_project_id: str | None = None
    vapid_public_key: str | None = None
    vapid_private_key_file: str | None = None
    vapid_subject: str | None = None
    host: str = "127.0.0.1"
    port: int = 8787

    @property
    def apns_enabled(self) -> bool:
        return all((self.apns_key_file, self.apns_key_id, self.apns_team_id))

    @property
    def fcm_enabled(self) -> bool:
        return bool(self.fcm_service_account_file and self.fcm_project_id)

    @property
    def webpush_enabled(self) -> bool:
        return all((self.vapid_public_key, self.vapid_private_key_file, self.vapid_subject))

    @classmethod
    def from_environ(cls, environ: Mapping[str, str] | None = None) -> "RelayConfig":
        env = os.environ if environ is None else environ
        credentials: tuple[str, ...] = ()
        path = env.get("PUSH_RELAY_CREDENTIALS_FILE")
        if path:
            lines = Path(path).read_text().splitlines()
            credentials = tuple(line.strip() for line in lines if line.strip())
        return cls(
            credentials=credentials,
            apns_key_file=env.get("APNS_KEY_FILE"),
            apns_key_id=env.get("APNS_KEY_ID"),
            apns_team_id=env.get("APNS_TEAM_ID"),
            apns_topic=env.get("APNS_TOPIC"),
            apns_production=env.get("APNS_PRODUCTION", "1") != "0",
            fcm_service_account_file=env.get("FCM_SERVICE_ACCOUNT_FILE"),
            fcm_project_id=env.get("FCM_PROJECT_ID"),
            vapid_public_key=env.get("VAPID_PUBLIC_KEY"),
            vapid_private_key_file=env.get("VAPID_PRIVATE_KEY_FILE"),
            vapid_subject=env.get("VAPID_SUBJECT"),
            host=env.get("PUSH_RELAY_HOST", "127.0.0.1"),
            port=int(env.get("PUSH_RELAY_PORT", "8787")),
        )
