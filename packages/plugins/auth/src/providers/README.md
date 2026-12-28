# `stackemic.plugins.auth.providers`

Authentication provider implementations used by the auth plugin/runtime.

## Providers
- `JWTProvider` + `JWTConfig` (`jwt.py`)
  - token creation and verification with one shared HMAC secret (`HS256`, `HS384`, `HS512`)
- `APIKeyProvider` (`api_keys.py`)
  - header-only API key extraction and one-record lookup by indexed public locator
  - bounded validation through `key_loader(locator)` and constant-time secret verification
  - returns the `user` attribute of the verified key record; a record without one raises `TypeError`
  - OpenAPI security scheme helper

## Scope
- This directory contains low-level auth strategy primitives.
- Plugin wiring, request context integration, and decorators live in `stackemic.plugins.auth`.
- `stackemic.plugins.auth.config.AuthConfig` is the runtime auth constructor config and only declares JWT settings.
- `stackemic.plugins.auth.runtime.SessionAuthResolver` is the single runtime auth resolver and is JWT bearer-only.

## Typical composition
- Runtime paths are JWT-only through `AuthConfig(jwt=...)` + `SessionAuthResolver`.
- `APIKeyProvider` is not the default runtime auth path; use it only where explicitly consumed.
