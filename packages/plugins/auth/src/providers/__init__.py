"""Authentication providers for Stackemic.

Providers handle the actual authentication logic:
- JWT: Token-based authentication
- OAuth2: Password flow for token generation
- API Keys: Key-based authentication
- External: Tokens of an external identity provider
"""

from .api_keys import APIKeyProvider, generate_api_key
from .external import ExternalIssuer
from .jwt import JWTConfig, JWTProvider
from .oauth2 import OAuth2PasswordFlow

__all__ = [
    "JWTProvider",
    "JWTConfig",
    "OAuth2PasswordFlow",
    "APIKeyProvider",
    "generate_api_key",
    "ExternalIssuer",
]
