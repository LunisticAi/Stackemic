"""The private credential files of the MCP servers of an application."""

from __future__ import annotations

import base64
import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from stackemic.adapters.sdk.application_context import load_application_invocation_context
from stackemic.tooling.toolbox import mcp_credentials

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX modes")

EXPIRES = datetime(2027, 12, 27, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _data_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_credentials, "credential_root", lambda: tmp_path / "credentials")


def _jwt(expires: datetime) -> str:
    claims = json.dumps({"exp": int(expires.timestamp())}).encode()
    body = base64.urlsafe_b64encode(claims).decode().rstrip("=")
    return f"header.{body}.signature"


def _write(token: str) -> Path:
    path = mcp_credentials.credential_file("stackemic-app-shop", "shop-1a2b", "support")
    mcp_credentials.write_credential(path, {"authorization": f"Bearer {token}"})
    return path


def test_the_path_names_owner_runtime_and_server(tmp_path: Path) -> None:
    path = mcp_credentials.credential_file("stackemic-app-shop", "shop-1a2b", "support")

    assert path == tmp_path / "credentials" / "stackemic-app-shop" / "shop-1a2b" / "support.json"


@pytest.mark.parametrize("name", ["", "..", "a/b", "../x", ".hidden"])
def test_a_name_that_leaves_the_folder_is_refused(name: str) -> None:
    with pytest.raises(ValueError, match="name"):
        mcp_credentials.credential_file("stackemic-app-shop", "shop", name)


def test_a_written_credential_loads_as_application_context() -> None:
    path = _write("opaque-token")

    context = load_application_invocation_context(
        provenance="installed-mcp",
        environ={"STACKEMIC_APPLICATION_CONTEXT_FILE": str(path)},
    )

    assert dict(context.headers) == {"authorization": "Bearer opaque-token"}
    assert mcp_credentials.is_ready(path)


@posix_only
def test_the_file_and_each_folder_are_private(tmp_path: Path) -> None:
    path = _write("opaque-token")

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    for folder in (path.parent, path.parent.parent, tmp_path / "credentials"):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700, folder


def test_a_missing_or_broken_file_is_not_ready(tmp_path: Path) -> None:
    assert not mcp_credentials.is_ready(tmp_path / "missing.json")
    for content in ("{broken", '{"headers": {"accept": "text/plain"}}'):
        path = _write("opaque-token")
        path.write_text(content, encoding="utf-8")
        assert not mcp_credentials.is_ready(path), content


@posix_only
def test_a_file_that_others_can_read_is_not_ready() -> None:
    path = _write("opaque-token")
    path.chmod(0o644)

    assert not mcp_credentials.is_ready(path)


def test_the_expiry_of_a_token_is_read() -> None:
    later = datetime.now(UTC) + timedelta(days=30)
    path = _write(_jwt(later))

    found = mcp_credentials.expires_at(path)

    assert found is not None and int(found.timestamp()) == int(later.timestamp())
    assert mcp_credentials.is_ready(path)


def test_an_expired_token_is_not_ready() -> None:
    path = _write(_jwt(datetime.now(UTC) - timedelta(days=1)))

    assert not mcp_credentials.is_ready(path)
    assert mcp_credentials.expires_at(path) is not None


@pytest.mark.parametrize("token", ["opaque-token", "a.!!!.c", "a.bm90LWpzb24.c", "a.W10.c"])
def test_a_token_without_an_expiry_counts_as_valid(token: str) -> None:
    path = _write(token)

    assert mcp_credentials.expires_at(path) is None
    assert mcp_credentials.is_ready(path)


def test_removal_takes_only_the_folder_of_its_owner() -> None:
    mine = _write("opaque-token")
    other = mcp_credentials.credential_file("stackemic-app-other", "other", "default")
    mcp_credentials.write_credential(other, {"authorization": "Bearer x"})

    assert mcp_credentials.remove_credentials("stackemic-app-shop")
    assert not mine.exists() and other.exists()
    assert not mcp_credentials.remove_credentials("stackemic-app-shop")
