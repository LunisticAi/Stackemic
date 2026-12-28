# stackemic-auth

First-party Stackemic authentication plugin package.

For multi-tenant applications, set `AuthConfig.tenant_claim` to a verified JWT
claim and declare `__tenant_key__` on every tenant-owned ORM model. Stackemic
then binds the claim as trusted request context and enforces it through the
`Session` proxy and bound SQLAlchemy session. Without both declarations,
Stackemic must be treated as non-tenant-enforcing. Use database row-level
security as a second boundary where available.
