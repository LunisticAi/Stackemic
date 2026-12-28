"""Unit tests for authentication utilities."""

import pytest
from stackemic.plugins.auth import utils as auth_utils
from stackemic.plugins.auth.utils import (
    BCRYPT_ROUNDS,
    constant_time_compare,
    generate_api_key,
    generate_secret_key,
    hash_password,
    needs_rehash,
    verify_password,
)


class TestPasswordHashing:
    """Tests for password hashing functions."""

    def test_hash_password_returns_string(self):
        """Test that hash_password returns a string."""
        hashed = hash_password("testpassword")
        assert isinstance(hashed, str)
        assert len(hashed) > 0
        assert hashed.startswith("$2")

    def test_hash_password_different_each_time(self):
        """Test that hashing same password produces different hashes (salting)."""
        password = "testpassword"
        hash1 = hash_password(password)
        hash2 = hash_password(password)
        assert hash1 != hash2

    def test_verify_password_correct(self):
        """Test password verification with correct password."""
        password = "mysecretpassword"
        hashed = hash_password(password)
        assert verify_password(password, hashed) is True

    def test_verify_password_incorrect(self):
        """Test password verification with incorrect password."""
        password = "mysecretpassword"
        hashed = hash_password(password)
        assert verify_password("wrongpassword", hashed) is False

    def test_verify_password_empty(self):
        """Test verification with empty passwords."""
        hashed = hash_password("")
        assert verify_password("", hashed) is True
        assert verify_password("notempty", hashed) is False

    def test_verify_password_unicode(self):
        """Test password with unicode characters."""
        password = "пароль123"
        hashed = hash_password(password)
        assert verify_password(password, hashed) is True
        assert verify_password("password123", hashed) is False

    def test_verify_password_rejects_unknown_hash_format(self):
        assert verify_password("secret", "scrypt$legacy") is False

    @pytest.mark.parametrize("password", ["a" * 73, "é" * 37])
    def test_hash_password_rejects_password_longer_than_72_bytes(self, password):
        with pytest.raises(ValueError, match="must not be longer than 72 bytes"):
            hash_password(password)

    @pytest.mark.parametrize("password", ["a" * 72, "é" * 36])
    def test_hash_password_accepts_72_byte_password(self, password):
        hashed = hash_password(password)
        assert verify_password(password, hashed) is True
        assert verify_password(password[:-1], hashed) is False

    def test_verify_password_rejects_overlong_password_without_bcrypt(self, monkeypatch):
        hashed = hash_password("a" * 72)

        def _fail(*_args, **_kwargs):
            raise AssertionError("bcrypt must not run for an overlong password")

        monkeypatch.setattr(auth_utils._require_bcrypt(), "checkpw", _fail)

        assert verify_password("a" * 73, hashed) is False

    def test_set_password_rejects_overlong_password_and_keeps_stored_hash(self):
        from stackemic.plugins.auth import BaseUser

        class OverlongPasswordUser(BaseUser):
            __tablename__ = "auth_utils_overlong_password_users"

        user = OverlongPasswordUser(id=1, email="member@example.test", token_version=0)
        user.set_password("current")
        stored = user.hashed_password
        version = user.token_version

        with pytest.raises(ValueError, match="must not be longer than 72 bytes"):
            user.set_password("a" * 73)

        assert user.hashed_password == stored
        assert user.token_version == version
        assert user.verify_password("current") is True
        assert user.verify_password("a" * 73) is False


class TestSecretKeyGeneration:
    """Tests for secret key generation."""

    def test_generate_secret_key_default_length(self):
        """Test default secret key length."""
        key = generate_secret_key()
        assert isinstance(key, str)
        assert len(key) > 32  # URL-safe base64 encoding

    def test_generate_secret_key_custom_length(self):
        """Test custom key length."""
        key = generate_secret_key(64)
        assert len(key) > 64

    def test_generate_secret_key_unique(self):
        """Test that keys are unique."""
        keys = [generate_secret_key() for _ in range(100)]
        assert len(set(keys)) == 100  # All unique


class TestAPIKeyGeneration:
    """Tests for API key generation."""

    def test_generate_api_key_contains_public_locator_and_secret(self):
        key = generate_api_key()
        prefix, locator, secret = key.split("_", 2)

        assert prefix == "sk"
        assert len(locator) == 16
        assert locator.isascii()
        assert locator.isalnum()
        assert len(secret) >= 32
        assert auth_utils.api_key_locator(key) == locator

    def test_generate_api_key_unique(self):
        """Test that API keys are unique."""
        keys = [generate_api_key() for _ in range(100)]
        assert len(set(keys)) == 100

    @pytest.mark.parametrize(
        "raw_key",
        [
            "",
            "sk",
            "sk_locator",
            "pk_0123456789abcdef_secret",
            "sk_not-hex-locator_secret",
            "sk_0123456789abcde_secret",
            "sk_0123456789abcdef_",
        ],
    )
    def test_api_key_locator_rejects_malformed_keys(self, raw_key):
        with pytest.raises(ValueError, match="malformed API key"):
            auth_utils.api_key_locator(raw_key)


class TestConstantTimeCompare:
    """Tests for constant time comparison."""

    def test_equal_strings(self):
        """Test comparison of equal strings."""
        assert constant_time_compare("secret", "secret") is True

    def test_unequal_strings(self):
        """Test comparison of unequal strings."""
        assert constant_time_compare("secret", "different") is False

    def test_empty_strings(self):
        """Test comparison of empty strings."""
        assert constant_time_compare("", "") is True

    def test_different_length_strings(self):
        """Test comparison of strings with different lengths."""
        assert constant_time_compare("short", "longer") is False


class TestNeedsRehash:
    """Tests for needs_rehash function."""

    def test_needs_rehash_fresh_hash(self):
        """Test that fresh hash doesn't need rehashing."""
        hashed = hash_password("password")
        result = needs_rehash(hashed)
        assert isinstance(result, bool)
        assert result is False

    def test_needs_rehash_for_mismatched_cost(self):
        bcrypt_module = auth_utils._require_bcrypt()
        legacy_hash = bcrypt_module.hashpw(
            b"password",
            bcrypt_module.gensalt(rounds=BCRYPT_ROUNDS - 1),
        ).decode("utf-8")
        assert needs_rehash(legacy_hash) is True

    def test_needs_rehash_for_unknown_hash_format(self):
        assert needs_rehash("scrypt$legacy") is True
