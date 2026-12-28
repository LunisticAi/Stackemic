"""The tables of the push application."""

from __future__ import annotations

from stackemic import BaseModel
from stackemic.schema import Float, Mapped, String, Text, mapped_column


class PushRegistration(BaseModel):
    """The push endpoint of one light member. The row ID is the node ID of the member."""

    __tablename__ = "stackemic_push_registrations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    p256dh: Mapped[str] = mapped_column(String(128), nullable=False)
    auth: Mapped[str] = mapped_column(String(32), nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    certificate: Mapped[str] = mapped_column(Text, nullable=False)
    registered_at: Mapped[float] = mapped_column(Float, nullable=False)


class PushSetting(BaseModel):
    """A transport setting (``relay`` or ``vapid``, as JSON). Only the network admin writes it."""

    __tablename__ = "stackemic_push_settings"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[float] = mapped_column(Float, nullable=False)


class PushSend(BaseModel):
    """One accepted send. It stays on the node that accepted it and drops duplicates."""

    __tablename__ = "stackemic_push_sends"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[float] = mapped_column(Float, nullable=False, index=True)
