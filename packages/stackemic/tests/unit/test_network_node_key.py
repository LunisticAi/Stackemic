"""A node key exists, and its node ID is known, before `network=` is enabled."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from stackemic import BaseModel, Stack, Stackemic
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.mesh import (
    LocalNetwork,
    LocalTransport,
    MembershipError,
    Network,
    create_node_key,
    import_node_key,
    read_node_id,
)
from stackemic.mesh.identity import NODE_KEY_FILE
from stackemic.tooling.cli import main
from stackemic.tooling.parser import build_parser


def _private_key_file(path: Path, seed: bytes = b"s" * 32) -> Path:
    path.write_bytes(seed)
    path.chmod(0o600)
    return path


def test_create_is_stable_and_private(tmp_path: Path) -> None:
    key_dir = tmp_path / "keys"

    node_id = create_node_key(key_dir)

    assert len(node_id) == 64
    assert create_node_key(key_dir) == node_id
    assert read_node_id(key_dir) == node_id
    assert (key_dir / NODE_KEY_FILE).stat().st_mode & 0o077 == 0
    assert key_dir.stat().st_mode & 0o077 == 0


def test_read_refuses_a_missing_key(tmp_path: Path) -> None:
    with pytest.raises(MembershipError, match="missing"):
        read_node_id(tmp_path / "keys")


def test_import_keeps_the_identity_of_the_source(tmp_path: Path) -> None:
    source = _private_key_file(tmp_path / "exported.key")
    source_id = import_node_key(tmp_path / "first", source)

    assert import_node_key(tmp_path / "second", source) == source_id
    assert import_node_key(tmp_path / "second", source) == source_id
    assert (tmp_path / "second" / NODE_KEY_FILE).stat().st_mode & 0o077 == 0


def test_import_refuses_to_replace_a_different_key(tmp_path: Path) -> None:
    key_dir = tmp_path / "keys"
    existing = create_node_key(key_dir)

    with pytest.raises(MembershipError, match="different node key"):
        import_node_key(key_dir, _private_key_file(tmp_path / "other.key"))

    assert read_node_id(key_dir) == existing


def test_import_refuses_a_public_or_malformed_source(tmp_path: Path) -> None:
    public = tmp_path / "public.key"
    public.write_bytes(b"s" * 32)
    public.chmod(0o644)
    short = _private_key_file(tmp_path / "short.key", b"short")

    with pytest.raises(MembershipError):
        import_node_key(tmp_path / "a", public)
    with pytest.raises(MembershipError, match="32 bytes"):
        import_node_key(tmp_path / "b", short)
    assert not (tmp_path / "b" / NODE_KEY_FILE).exists()


def test_network_uses_the_key_created_before_it(tmp_path: Path) -> None:
    class KeyNote(BaseModel):
        __tablename__ = "node_key_notes"
        title: str

    key_dir = tmp_path / "keys"
    node_id = create_node_key(key_dir)

    api = Stackemic(
        "node-key-first",
        stacks=[Stack(KeyNote)],
        database=SQLite(str(tmp_path / "app.db")),
        network=Network(
            transport=LocalTransport(LocalNetwork()), roles=("client",), key_dir=key_dir
        ),
        project_root=tmp_path,
        access=Access(permissions=("client", "runner")),
    )

    assert api.network.node_id == node_id


def test_key_commands_need_no_application(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    key_dir = str(tmp_path / "keys")
    assert build_parser().parse_args(["network", "key", "show", "--key-dir", key_dir])

    assert main(["network", "key", "create", "--key-dir", key_dir]) == 0
    created = json.loads(capsys.readouterr().out)
    assert main(["network", "key", "show", "--key-dir", key_dir]) == 0
    assert json.loads(capsys.readouterr().out) == created

    source = _private_key_file(tmp_path / "exported.key")
    other = str(tmp_path / "other")
    assert main(["network", "key", "import", "--key-dir", other, str(source)]) == 0
    assert len(json.loads(capsys.readouterr().out)["node"]) == 64


def test_key_command_failure_is_a_json_error(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    assert main(["network", "key", "show", "--key-dir", str(tmp_path / "keys")]) == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"]
    assert os.path.basename(str(tmp_path)) not in error["message"]
