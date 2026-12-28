"""Unit tests for JWT authentication provider."""

from datetime import datetime, timedelta, timezone

import pytest

# Skip if pyjwt not installed
pytest.importorskip("jwt")

from stackemic.plugins.auth.providers.jwt import JWTConfig, JWTProvider


class TestJWTConfig:
    """Tests for JWTConfig."""

    def test_config_with_minimal_options(self):
        """Test config with only required options."""
        config = JWTConfig(secret_key="testsecretkey123456789012345678901234")
        assert config.algorithm == "HS256"
        assert config.access_token_expire_minutes == 30
        assert config.refresh_token_expire_days == 7

    def test_config_with_custom_options(self):
        """Test config with custom options."""
        config = JWTConfig(
            secret_key="k" * 48,
            algorithm="HS384",
            access_token_expire_minutes=60,
            refresh_token_expire_days=14,
            issuer="test-app",
            audience=["api", "web"],
        )
        assert config.algorithm == "HS384"
        assert config.access_token_expire_minutes == 60
        assert config.refresh_token_expire_days == 14
        assert config.issuer == "test-app"
        assert config.audience == ["api", "web"]

    def test_config_empty_secret_raises(self):
        """Test that empty secret key raises error."""
        with pytest.raises(ValueError, match="secret_key is required"):
            JWTConfig(secret_key="")

    def test_config_short_secret_raises(self):
        """Test that short secret key raises an error."""
        with pytest.raises(ValueError, match="at least 32 bytes for HS256"):
            JWTConfig(secret_key="short")

    @pytest.mark.parametrize(
        ("algorithm", "minimum"),
        [("HS256", 32), ("HS384", 48), ("HS512", 64)],
    )
    def test_config_requires_key_as_long_as_the_hash_output(self, algorithm, minimum):
        with pytest.raises(ValueError, match=f"at least {minimum} bytes for {algorithm}"):
            JWTConfig(secret_key="k" * (minimum - 1), algorithm=algorithm)

        assert JWTConfig(secret_key="k" * minimum, algorithm=algorithm).algorithm == algorithm

    def test_config_measures_key_length_in_bytes(self):
        assert JWTConfig(secret_key="é" * 16).secret_key == "é" * 16
        with pytest.raises(ValueError, match="at least 32 bytes for HS256"):
            JWTConfig(secret_key="é" * 15)

    def test_config_accepts_bytes_secret_of_the_minimum_length(self):
        provider = JWTProvider(JWTConfig(secret_key=b"k" * 32))

        payload = provider.verify_token(
            provider.create_access_token({"sub": "user123"}, token_version=0)
        )

        assert payload is not None
        assert payload["sub"] == "user123"
        with pytest.raises(ValueError, match="at least 32 bytes for HS256"):
            JWTConfig(secret_key=b"k" * 31)

    @pytest.mark.parametrize("algorithm", ["none", "RS256", "ES256", "PS256", "hs256", ""])
    def test_config_rejects_algorithm_outside_allowlist(self, algorithm):
        with pytest.raises(ValueError, match="algorithm must be one of HS256, HS384, HS512"):
            JWTConfig(secret_key="k" * 64, algorithm=algorithm)

    @pytest.mark.parametrize("algorithm", ["HS256", "HS384", "HS512"])
    def test_every_allowed_algorithm_signs_and_verifies(self, algorithm):
        provider = JWTProvider(JWTConfig(secret_key="k" * 64, algorithm=algorithm))

        payload = provider.verify_token(
            provider.create_access_token({"sub": "user123"}, token_version=0)
        )

        assert payload is not None
        assert payload["sub"] == "user123"


class TestJWTProvider:
    """Tests for JWTProvider."""

    @pytest.fixture
    def jwt_provider(self):
        """Create JWT provider for tests."""
        config = JWTConfig(secret_key="testsecretkey123456789012345678901234")
        return JWTProvider(config)

    def test_create_access_token(self, jwt_provider):
        """Test access token creation."""
        token = jwt_provider.create_access_token({"sub": "user123"}, token_version=0)
        assert isinstance(token, str)
        assert len(token) > 0

    def test_create_refresh_token(self, jwt_provider):
        """Test refresh token creation."""
        token = jwt_provider.create_refresh_token({"sub": "user123"}, token_version=0)
        assert isinstance(token, str)
        assert len(token) > 0

    def test_verify_access_token(self, jwt_provider):
        """Test access token verification."""
        token = jwt_provider.create_access_token({"sub": "user123"}, token_version=0)
        payload = jwt_provider.verify_token(token)

        assert payload is not None
        assert payload["sub"] == "user123"
        assert payload["type"] == "access"

    def test_verify_refresh_token(self, jwt_provider):
        """Test refresh token verification."""
        token = jwt_provider.create_refresh_token({"sub": "user123"}, token_version=0)
        payload = jwt_provider.verify_token(token, token_type="refresh")

        assert payload is not None
        assert payload["sub"] == "user123"
        assert payload["type"] == "refresh"

    def test_verify_wrong_token_type(self, jwt_provider):
        """Test verification fails for wrong token type."""
        access_token = jwt_provider.create_access_token({"sub": "user123"}, token_version=0)
        # Verify as refresh should fail
        payload = jwt_provider.verify_token(access_token, token_type="refresh")
        assert payload is None

    def test_verify_invalid_token(self, jwt_provider):
        """Test verification fails for invalid token."""
        payload = jwt_provider.verify_token("invalid.token.here")
        assert payload is None

    def test_verify_tampered_token(self, jwt_provider):
        """Test verification fails for tampered token."""
        token = jwt_provider.create_access_token({"sub": "user123"}, token_version=0)
        # Tamper with the token
        tampered = token[:-5] + "xxxxx"
        payload = jwt_provider.verify_token(tampered)
        assert payload is None

    @pytest.mark.parametrize("missing_claim", ["exp", "iat", "type"])
    def test_verify_rejects_signed_token_missing_required_claim(
        self,
        jwt_provider,
        missing_claim,
    ):
        import jwt

        claims = {
            "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
            "iat": datetime.now(timezone.utc),
            "sub": "user123",
            "type": "access",
        }
        claims.pop(missing_claim)
        token = jwt.encode(
            claims,
            jwt_provider.config.secret_key,
            algorithm=jwt_provider.config.algorithm,
        )

        assert jwt_provider.verify_token(token) is None

    def test_get_token_expiry(self, jwt_provider):
        """Test getting token expiry time."""
        token = jwt_provider.create_access_token({"sub": "user123"}, token_version=0)
        expiry = jwt_provider.get_token_expiry(token)

        assert expiry is not None
        # Token should expire in the future
        from datetime import datetime, timezone

        assert expiry > datetime.now(timezone.utc)

    def test_custom_expiration(self, jwt_provider):
        """Test custom token expiration."""
        token = jwt_provider.create_access_token(
            {"sub": "user123"},
            expires_delta=timedelta(minutes=5),
            token_version=0,
        )
        expiry = jwt_provider.get_token_expiry(token)

        # Should be roughly 5 minutes from now
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc)
        diff = (expiry - now).total_seconds()
        assert 290 < diff < 310  # 5 minutes +/- 10 seconds

    def test_decode_token(self, jwt_provider):
        """Test reading the claims of a signed token."""
        token = jwt_provider.create_access_token(
            {"sub": "user123", "data": "test"}, token_version=0
        )
        payload = jwt_provider.decode_token(token)

        assert payload["sub"] == "user123"
        assert payload["data"] == "test"

    def test_decode_token_reads_expired_token(self, jwt_provider):
        token = jwt_provider.create_access_token(
            {"sub": "user123"},
            token_version=0,
            expires_delta=timedelta(minutes=-5),
        )

        assert jwt_provider.verify_token(token) is None
        assert jwt_provider.decode_token(token)["sub"] == "user123"
        assert jwt_provider.get_token_expiry(token) < datetime.now(timezone.utc)

    def test_decode_token_rejects_wrong_signature(self, jwt_provider):
        import jwt

        other = JWTProvider(JWTConfig(secret_key="o" * 32))
        token = other.create_access_token({"sub": "user123"}, token_version=0)

        with pytest.raises(jwt.InvalidSignatureError):
            jwt_provider.decode_token(token)
        assert jwt_provider.get_token_expiry(token) is None

    def test_token_with_extra_claims(self, jwt_provider):
        """Test token with additional claims."""
        token = jwt_provider.create_access_token(
            {
                "sub": "user123",
                "role": "admin",
                "permissions": ["read", "write"],
            },
            token_version=0,
        )
        payload = jwt_provider.verify_token(token)

        assert payload["role"] == "admin"
        assert payload["permissions"] == ["read", "write"]


class TestJWTProviderWithIssuer:
    """Tests for JWT provider with issuer configuration."""

    @pytest.fixture
    def jwt_provider(self):
        """Create JWT provider with issuer."""
        config = JWTConfig(
            secret_key="testsecretkey123456789012345678901234",
            issuer="test-app",
        )
        return JWTProvider(config)

    def test_token_includes_issuer(self, jwt_provider):
        """Test that token includes issuer claim."""
        token = jwt_provider.create_access_token({"sub": "user123"}, token_version=0)
        payload = jwt_provider.decode_token(token)
        assert payload.get("iss") == "test-app"

    def test_verify_checks_issuer(self, jwt_provider):
        """Test that verification checks issuer."""
        # Create token with different issuer
        import jwt

        different_token = jwt.encode(
            {"sub": "user123", "type": "access", "exp": 9999999999, "iss": "other-app"},
            jwt_provider.config.secret_key,
            algorithm=jwt_provider.config.algorithm,
        )

        # Verification should fail due to issuer mismatch
        payload = jwt_provider.verify_token(different_token)
        assert payload is None

    def test_verify_requires_configured_issuer_claim(self, jwt_provider):
        import jwt

        token = jwt.encode(
            {
                "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
                "iat": datetime.now(timezone.utc),
                "sub": "user123",
                "type": "access",
            },
            jwt_provider.config.secret_key,
            algorithm=jwt_provider.config.algorithm,
        )

        assert jwt_provider.verify_token(token) is None


class TestJWTProviderWithAudience:
    """Tests for JWT provider with audience configuration."""

    @pytest.fixture
    def jwt_provider(self):
        config = JWTConfig(
            secret_key="testsecretkey123456789012345678901234",
            audience=["api", "web"],
        )
        return JWTProvider(config)

    def test_refresh_token_includes_audience(self, jwt_provider):
        token = jwt_provider.create_refresh_token({"sub": "user123"}, token_version=0)
        payload = jwt_provider.verify_token(token, token_type="refresh")
        assert payload is not None
        assert payload.get("aud") == ["api", "web"]

    def test_verify_refresh_token_with_audience(self, jwt_provider):
        token = jwt_provider.create_refresh_token({"sub": "user123"}, token_version=0)
        payload = jwt_provider.verify_token(token, token_type="refresh")
        assert payload is not None
        assert payload["sub"] == "user123"
        assert payload["aud"] == ["api", "web"]

    def test_verify_requires_configured_audience_claim(self, jwt_provider):
        import jwt

        token = jwt.encode(
            {
                "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
                "iat": datetime.now(timezone.utc),
                "sub": "user123",
                "type": "refresh",
            },
            jwt_provider.config.secret_key,
            algorithm=jwt_provider.config.algorithm,
        )

        assert jwt_provider.verify_token(token, token_type="refresh") is None

    def test_decode_token_reads_token_with_audience(self, jwt_provider):
        token = jwt_provider.create_access_token({"sub": "user123"}, token_version=0)

        payload = jwt_provider.decode_token(token)

        assert payload["sub"] == "user123"
        assert payload["aud"] == ["api", "web"]

    def test_get_token_expiry_reads_token_with_audience(self, jwt_provider):
        token = jwt_provider.create_access_token({"sub": "user123"}, token_version=0)

        expiry = jwt_provider.get_token_expiry(token)

        assert expiry is not None
        assert expiry > datetime.now(timezone.utc)
