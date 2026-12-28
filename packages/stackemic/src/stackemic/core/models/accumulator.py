from __future__ import annotations

import json
from typing import Any, Mapping, cast

from sqlalchemy import Column, Integer, String, Text

from .base import BaseModel


class AccumulatorModel(BaseModel):
    """Reusable persisted JSON-object accumulator with optimistic version metadata."""

    key: str = cast(Any, Column(String(255), nullable=False, unique=True))
    payload_json: str = cast(Any, Column(Text, nullable=False, default="{}"))
    version: int = cast(Any, Column(Integer, nullable=False, default=0))

    def payload(self) -> dict[str, Any]:
        raw_payload = self.payload_json or "{}"
        try:
            payload = json.loads(raw_payload)
        except json.JSONDecodeError as exc:
            raise ValueError("payload_json must contain a JSON object") from exc
        if not isinstance(payload, dict):
            raise ValueError("payload_json must contain a JSON object")
        return payload

    def replace_payload(self, payload: Mapping[str, Any]) -> None:
        if not isinstance(payload, Mapping):
            raise TypeError("payload must be a JSON object")
        self.payload_json = json.dumps(dict(payload), sort_keys=True)
        self.version = int(self.version or 0) + 1

    def patch_payload(self, updates: Mapping[str, Any]) -> None:
        if not isinstance(updates, Mapping):
            raise TypeError("payload must be a JSON object")
        payload = self.payload()
        payload.update(dict(updates))
        self.replace_payload(payload)
