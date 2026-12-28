# `stackemic.plugins.auth`

Runtime auth plugin for `Stackemic(...)`.

## When to use
Use `Auth` when your API needs authenticated routes and permission checks through decorator options (`auth=`, `permissions=`).

## What this plugin provides
- Auth runtime initialization from `AuthConfig`
- Session-aware user resolution (same request `Session` proxy as endpoint logic)
- Optional custom `auth_policy` injection

## Activation
```python
from stackemic import Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.providers import JWTConfig

api = Stackemic(
    "app",
    stacks=[User],
    database=SQLite("app.db"),
    plugins=[
        Auth(
            AuthConfig(
                jwt=JWTConfig(secret_key="replace-with-a-secret-of-32-bytes-or-more"),
                user_model=User,
            )
        )
    ],
    mode="dev",
)
app = api.app
```

## Roles and permissions

The code declares the permissions and the roles. A route names the permissions that it needs. A
user holds role or permission names in rows.

```python
from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship
from stackemic import GET, Stack
from stackemic.access import Access
from stackemic.plugins.auth import BaseUser, BaseUserRole, assign_user_roles

access = Access(
    permissions=("reports.read", "reports.write"),
    roles={"editor": ("reports.read", "reports.write")},
    requires={"reports.write": ("reports.read",)},
)


class UserRole(BaseUserRole):
    __tablename__ = "user_roles"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))


class User(BaseUser):
    __tablename__ = "users"

    roles: Mapped[list[UserRole]] = relationship(
        "UserRole", lazy="selectin", cascade="all, delete-orphan"
    )


class Accounts(Stack(User)):
    @GET("me", auth=True)
    def me(self):
        return {"id": self.current_user.id, "granted": self.current_user.granted}

    @GET("reports", permissions=["reports.read"])
    def reports(self):
        return {"ok": True}


assign_user_roles(user, ["editor"], access=access, model=UserRole)
```

Pass the model to the application with `Stackemic(access=access, ...)`.

Rules:
- Access auth identity through `self.current_user`.
- `auth=` and `permissions=` are the route-policy controls.
- `assign_user_roles` refuses an undeclared name and a grant that misses a requirement.
- HTTP payload/query/path parameters are separate from runtime context.

## Custom policy hook
```python
def auth_policy(spec, request, config):
    # Add custom checks on top of the permission metadata.
    return None

api = Stackemic(
    "app",
    stacks=[User],
    database=SQLite("app.db"),
    plugins=[
        Auth(
            AuthConfig(
                jwt=JWTConfig(secret_key="replace-with-a-secret-of-32-bytes-or-more"),
                user_model=User,
            ),
            auth_policy=auth_policy,
        )
    ],
)
```

## Related guide
For the full plugin matrix and integration patterns, see `docs/user/10-reference/16-plugin-contracts.md`.

## API Key Storage Contract (Hash-First)

`BaseAPIKey` now stores only:

- `key_locator`
- `key_hash`

Raw API keys are never persisted as model fields. Generated keys use
`sk_<16-character-locator>_<secret>`. `key_locator` has a unique database index,
so authentication loads at most one record before constant-time hash verification.

```python
from stackemic import Session
from stackemic.plugins.auth import BaseAPIKey, generate_api_key


class APIKey(BaseAPIKey):
    __tablename__ = "api_keys"


record = APIKey(name="ci-bot", user_id=1)
raw_key = generate_api_key()
record.set_key(raw_key)
Session.add(record)
Session.commit()
```

Runtime providers must query one record by `key_locator` and authenticate through
`verify_key(raw_key)`. A loader that returns a list of candidates, and a key without a locator
(`sk_<secret>`), are rejected.
