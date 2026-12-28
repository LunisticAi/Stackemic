from __future__ import annotations

from pathlib import Path


def test_auth_docs_name_each_accepted_credential() -> None:
    root = Path(__file__).resolve().parents[4]

    files = [
        {
            "name": "provider readme",
            "path": root / "packages/plugins/auth/src/providers/README.md",
            "must_include": ["jwt", "apikeyprovider", "sessionauthresolver"],
            "must_include_case_sensitive": ["header-only"],
            "must_not_include": [
                "provider chain",
                "one or more providers",
                "Authorization: Bearer",
                "supported runtime auth path",
            ],
            "require_bearer": False,
        },
        {
            "name": "runtime auth",
            "path": root / "docs/user/09-operate/02-security.md",
            "must_include": [
                "authorization: bearer",
                "jwt",
                "x-api-key:",
                "a request carries one credential, always in a header",
                "api keys are off until you set `api_keys`",
                "never ship one in a frontend",
            ],
            "must_not_include": [
                "apikeyprovider",
                "api key contract",
                "provider chain",
                "one or more providers",
            ],
            "require_bearer": True,
        },
        {
            "name": "security guide",
            "path": root / "docs/user/09-operate/02-security.md",
            "must_include": [
                "apps are fail-closed on http and websocket endpoints",
                "anonymous requests are refused by default",
                "runtime-control token",
                "old generation token remains invalid",
                "authentication contract changes",
                "unique indexed locator",
                "shared api-key prefixes and candidate-list scans",
            ],
            "must_not_include": [
                'policy_defaults={"auth": {"enabled": false, "required": false}}',
                "key_prefix + key_hash",
                "provider chain",
                "one or more providers",
            ],
            "require_bearer": False,
        },
        {
            "name": "API key locator migration",
            "path": root / "docs/user/09-operate/04-migrations-and-recovery.md",
            "must_include": [
                "api key locator migration",
                "revoke and remove all existing api-key rows",
                "unique index on `key_locator`",
                "replacement keys with `generate_api_key()`",
            ],
            "must_not_include": ["legacy keys remain valid"],
            "require_bearer": False,
        },
        {
            "name": "readme",
            "path": root / "README.md",
            "must_include": [
                'policy_defaults={"auth": {"enabled": false, "required": false}}',
                "stackemic(",
                "database=sqlite(",
                "from stackemic.databases import sqlite",
            ],
            "must_not_include": [
                "provider chain",
                "one or more providers",
            ],
            "require_bearer": False,
        },
        {
            "name": "runtime bootstrap",
            "path": root / "docs/user/09-operate/06-bootstrap.md",
            "must_include": [
                "production defaults disable all runtime tools",
                "development defaults enable health/readiness plus devtools/artifacts over loopback only",
                "/_stackemic/artifacts",
                "/_stackemic/devtools/view",
                "/_stackemic/runtime",
                "there is no built-in metrics endpoint",
                'stackemic("my-project-key", ...)',
            ],
            "must_not_include": [
                "x-correlation-id",
                "publishes strict runtime artifacts automatically",
                "runtimedevtoolsconfig(enabled=true, loopback_only=true)",
            ],
            "require_bearer": False,
        },
    ]

    for entry in files:
        path = entry["path"]
        text = path.read_text(encoding="utf-8")
        lowered = text.lower()

        assert entry["name"]
        for phrase in entry["must_not_include"]:
            assert phrase not in lowered

        for needle in entry["must_include"]:
            assert needle in lowered

        for needle in entry.get("must_include_case_sensitive", []):
            assert needle in text

        if entry["require_bearer"]:
            assert "authorization: bearer" in lowered
            assert "Authorization: Bearer" in text
