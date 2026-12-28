from __future__ import annotations

import os
import stat

import pytest

pytest.importorskip("cryptography")

from stackemic.mesh import MembershipError, NetworkConfigError
from stackemic.mesh.identity import (
    ensure_key_dir,
    ensure_private_dir,
    load_or_create_seed,
    load_seed,
    public_id,
    read_private_text,
    sign,
    verify,
)
from stackemic.security.files import write_private_text

posix_only = pytest.mark.skipif(os.name == "nt", reason="POSIX modes")


@posix_only
def test_key_dir_and_seed_modes(tmp_path):
    key_dir = ensure_key_dir(tmp_path / "keys" / "node")
    assert stat.S_IMODE(key_dir.stat().st_mode) == 0o700
    seed = load_or_create_seed(key_dir / "node.key")
    assert len(seed) == 32
    assert stat.S_IMODE((key_dir / "node.key").stat().st_mode) == 0o600
    assert load_or_create_seed(key_dir / "node.key") == seed


@posix_only
def test_wrong_directory_mode_is_refused(tmp_path):
    path = tmp_path / "open"
    path.mkdir(mode=0o755)
    os.chmod(path, 0o755)
    with pytest.raises(MembershipError):
        ensure_key_dir(path)


@posix_only
def test_private_dir_is_created_with_mode_0700(tmp_path):
    path = ensure_private_dir(
        tmp_path / "a" / "b", error=NetworkConfigError, label="blob directory"
    )
    assert path == tmp_path / "a" / "b"
    assert stat.S_IMODE(path.stat().st_mode) == 0o700


@posix_only
def test_private_dir_refuses_a_shared_directory_with_the_given_error(tmp_path):
    path = tmp_path / "shared"
    path.mkdir()
    os.chmod(path, 0o770)
    with pytest.raises(NetworkConfigError) as caught:
        ensure_private_dir(path, error=NetworkConfigError, label="blob directory")
    assert str(caught.value).startswith("blob directory is not private")


@posix_only
def test_symlinked_key_file_is_refused(tmp_path):
    key_dir = ensure_key_dir(tmp_path / "k")
    target = tmp_path / "elsewhere"
    target.write_bytes(os.urandom(32))
    os.chmod(target, 0o600)
    (key_dir / "node.key").symlink_to(target)
    with pytest.raises(MembershipError):
        load_or_create_seed(key_dir / "node.key")


def test_wrong_seed_length_is_refused(tmp_path):
    key_dir = ensure_key_dir(tmp_path / "k")
    path = key_dir / "node.key"
    path.write_bytes(b"short")
    os.chmod(path, 0o600)
    with pytest.raises(MembershipError):
        load_or_create_seed(path)
    with pytest.raises(MembershipError):
        load_seed(path)


def test_load_seed_missing(tmp_path):
    with pytest.raises(MembershipError):
        load_seed(tmp_path / "absent.key")


def test_public_id_is_stable_hex():
    seed = bytes(range(32))
    node_id = public_id(seed)
    assert node_id == public_id(seed)
    assert len(node_id) == 64 and node_id == node_id.lower()
    int(node_id, 16)


def test_sign_and_verify():
    seed = os.urandom(32)
    signature = sign(seed, b"message")
    verify(public_id(seed), b"message", signature)
    with pytest.raises(MembershipError):
        verify(public_id(seed), b"other", signature)
    tampered = bytes([signature[0] ^ 1]) + signature[1:]
    with pytest.raises(MembershipError):
        verify(public_id(seed), b"message", tampered)
    with pytest.raises(MembershipError):
        verify("zz", b"message", signature)


@posix_only
def test_atomic_private_text(tmp_path):
    key_dir = ensure_key_dir(tmp_path / "k")
    path = key_dir / "certificate.json"
    write_private_text(path, "one")
    write_private_text(path, "two")
    assert read_private_text(path) == "two"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert sorted(item.name for item in key_dir.iterdir()) == ["certificate.json"]
