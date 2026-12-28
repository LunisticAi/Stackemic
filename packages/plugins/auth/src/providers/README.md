# `stackemic.plugins.auth.providers`

Authentication provider implementations used by the auth plugin/runtime.

## Providers
- `JWTProvider` + `JWTConfig` (`jwt.py`)
  - token creation and verification with one shared HMAC secret (`HS256`, `HS384`, `HS512`)
- `ExternalIssuer` (`external.py`)
  - verification of the tokens that an external identity provider signs, with its published keys
  - asymmetric algorithms only, one exact issuer, and a required audience
- `APIKeyProvider` (`api_keys.py`)
  - header-only API key extraction and one-record lookup by indexed public locator
  - bounded validation through `key_loader(locator)` and constant-time secret verification
  - returns the `user` attribute of the verified key record; a record without one raises `TypeError`
  - OpenAPI security scheme helper

## Scope
- This directory contains low-level auth strategy primitives.
- Plugin wiring, request context integration, and decorators live in `stackemic.plugins.auth`.
- `stackemic.plugins.auth.config.AuthConfig` is the runtime auth constructor config: JWT settings, external issuers, and the API key model.
- `stackemic.plugins.auth.runtime.SessionAuthResolver` is the single runtime auth resolver. A bearer token decides alone; a request without one can use `X-API-Key`.

## Typical composition
- `AuthConfig(jwt=..., external_issuers=[...], api_keys=APIKey)` + `SessionAuthResolver` cover each runtime path.
- `APIKeyProvider` serves a custom header or store; call it from an `auth_policy`.
