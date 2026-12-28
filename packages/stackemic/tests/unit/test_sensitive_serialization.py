from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from stackemic.adapters.sdk import to_json_compatible
from stackemic.plugins.auth import BaseAPIKey, BaseUser


class _SerializableUser(BaseUser):
    __tablename__ = "sensitive_serializer_users"


class _SerializerOverrideUser(BaseUser):
    __tablename__ = "sensitive_serializer_override_users"
    __serialization_exclude__: ClassVar[frozenset[str]] = frozenset()


class _SerializableAPIKey(BaseAPIKey):
    __tablename__ = "sensitive_serializer_api_keys"


@dataclass
class _SensitiveDataclass:
    visible: str
    secret: str
    __serialization_exclude__: ClassVar[frozenset[str]] = frozenset({"secret"})


@dataclass
class _NestedSensitiveDataclass:
    nested: _SensitiveDataclass


class _SensitiveModelDump:
    __serialization_exclude__ = frozenset({"secret"})

    def model_dump(self) -> dict[str, str]:
        return {"visible": "model-dump", "secret": "hidden"}


class _SensitiveDictMethod:
    __serialization_exclude__ = frozenset({"secret"})

    def dict(self) -> dict[str, str]:
        return {"visible": "dict-method", "secret": "hidden"}


class _SensitivePublicObject:
    __serialization_exclude__ = frozenset({"secret"})

    def __init__(self) -> None:
        self.visible = "public-object"
        self.secret = "hidden"


def _user(model: type[BaseUser] = _SerializableUser) -> BaseUser:
    return model(
        id=7,
        email="user@example.com",
        hashed_password="password-hash-secret",
        is_active=True,
        is_superuser=False,
    )


def _api_key() -> BaseAPIKey:
    return _SerializableAPIKey(
        id=8,
        key_locator="0123456789abcdef",
        key_hash="api-key-hash-secret",
        name="Production",
        user_id=7,
        is_active=True,
    )


def test_auth_credentials_are_excluded_from_direct_and_nested_model_serialization() -> None:
    payload = {
        "user": _user(),
        "nested": [
            {"user": _user()},
            (_api_key(),),
        ],
        "key": _api_key(),
    }

    serialized = to_json_compatible(payload)

    assert serialized["user"]["email"] == "user@example.com"
    assert serialized["user"]["is_active"] is True
    assert "hashed_password" not in serialized["user"]
    assert "hashed_password" not in serialized["nested"][0]["user"]
    assert serialized["key"]["key_locator"] == "0123456789abcdef"
    assert serialized["key"]["name"] == "Production"
    assert "key_hash" not in serialized["key"]
    assert "key_hash" not in serialized["nested"][1][0]
    assert "password-hash-secret" not in repr(serialized)
    assert "api-key-hash-secret" not in repr(serialized)


def test_subclass_cannot_clear_inherited_sensitive_field_exclusions() -> None:
    serialized = to_json_compatible(_user(_SerializerOverrideUser))

    assert serialized["email"] == "user@example.com"
    assert "hashed_password" not in serialized


def test_explicit_exclusions_apply_to_every_generic_object_conversion_path() -> None:
    values: list[tuple[Any, str]] = [
        (_SensitiveDataclass(visible="dataclass", secret="hidden"), "dataclass"),
        (_SensitiveModelDump(), "model-dump"),
        (_SensitiveDictMethod(), "dict-method"),
        (_SensitivePublicObject(), "public-object"),
    ]

    for value, expected_visible in values:
        assert to_json_compatible(value) == {"visible": expected_visible}


def test_nested_dataclass_retains_its_own_exclusion_metadata() -> None:
    value = _NestedSensitiveDataclass(nested=_SensitiveDataclass(visible="nested", secret="hidden"))

    assert to_json_compatible(value) == {"nested": {"visible": "nested"}}
