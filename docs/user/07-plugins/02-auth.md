# Auth

## Purpose and ownership

`Auth` lets signed-in users call your routes. A request carries a JWT bearer token, and
each route can name a permission.

```text
Bearer token ─▶ verify it ─▶ load the user ─▶ check permission ─▶ endpoint
```

A failed check answers `403`. The user must exist and be active.

## Install

```bash
uv add 'stackemic[starlette]' stackemic-auth
uv add --dev httpx  # for the in-process test client on this page
```

## Configure

### A protected application

Give `Auth` a JWT secret and your user model. Every route then needs a signed-in user,
except with `auth=False`.

```bash
export AUTH_SECRET="$(uv run python -c 'import secrets; print(secrets.token_urlsafe(48))')"
```

```python title="app.py"
import os

from stackemic import GET, BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.auth import Auth, AuthConfig, get_current_user
from stackemic.plugins.auth.providers import JWTConfig

class User(BaseModel):  # its own class: Auth and the seeds need the model
    __tablename__ = "users"
    id: int
    name: str
    role: str
    is_active: bool

    @property
    def granted(self):  # the role and permission names that the user holds
        return (self.role,)

class Users(Stack(User)):
    @GET("me")  # closed by default: a signed-in caller is required
    def me(self):
        return {"name": get_current_user().name}

    @GET("admin", permissions=["admin"])  # also needs the `admin` permission
    def admin(self):
        return {"name": get_current_user().name}

    @GET("health", auth=False)  # public
    def health(self):
        return {"ok": True}

jwt_config = JWTConfig(secret_key=os.environ["AUTH_SECRET"])
api = Stackemic(
    "protected-users",
    stacks=[Users],
    database=SQLite(":memory:"),
    prefix="/api",
    plugins=[Auth(config=AuthConfig(jwt=jwt_config, user_model=User))],
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    seeds={User: [  # test users, not a login flow
        {"id": 1, "name": "Member", "role": "member", "is_active": True},
        {"id": 2, "name": "Admin", "role": "admin", "is_active": True},
        {"id": 3, "name": "Disabled", "role": "admin", "is_active": False},
    ]},
    seed_on_startup=True,
)
app = api.app
```

Call it as user 1:

```python title="call.py"
from app import api, jwt_config
from stackemic.plugins.auth.providers import JWTProvider
from stackemic.tooling.testing.helpers import LifespanTestClient

token = JWTProvider(jwt_config).create_access_token({"sub": "1"}, token_version=0)
member = {"Authorization": f"Bearer {token}"}

with LifespanTestClient(api.app) as client:
    for path, headers in [("health", {}), ("me", {}), ("me", member), ("admin", member)]:
        response = client.get(f"/api/users/{path}", headers=headers)
        body = response.json()
        print(response.status_code, f"{path:7}", body.get("detail", {}).get("message") or body)
```

```bash
uv run python call.py
```

```text
200 health  {'ok': True}
403 me      Authentication required
200 me      {'name': 'Member'}
403 admin   Missing required permission(s): ['admin']
```

`Auth` creates no login, signup, password-reset, or refresh routes: you write them.

### Choose who can call a route



| You write | Who gets in |
| --- | --- |
| `@GET` | Any signed-in, active user. |
| `@GET(auth=False)` | Everyone. No user is bound, even when a token is sent. |
| `@GET(auth={"required": False})` | Everyone. A valid token still binds the user. |
| `@GET(permissions=["a", "b"])` | A user who holds `a` or `b`. |
| `@GET(auth={"permissions": ["a", "b"], "require_all_permissions": True})` | A user who holds `a` and `b`. |
| `@WEBSOCKET("/live", auth={"permissions": ["a"]})` | A user who holds `a`. Others get close code `1008`. |
| `__auth__ = {"permissions": ["a"]}` on a model or stack | The default for its routes. `{"required": False}` makes them public. |



A user with `is_superuser` passes every permission check.

- A route names permissions, not roles.
- Declare each name except `admin` in `Stackemic(access=...)` ([Roles and permissions](#roles)),
  or the application does not start.
- A name in `granted` that the application does not declare grants nothing.

### Read the current user

`get_current_user()` gives the user object or `None`. `current_user.email` reads
an attribute, and raises `AuthenticationRequired` without a user. `current_user.get()`,
`User.current()` (on a [`BaseUser`](#roles) model), `self.current_user`, and `self.request.state.user` give the
same user. In a test or middleware, bind one with `token = set_current_user(user)`, and
undo it with `reset_current_user(token)`.

### Options

`Auth(config=None, auth_policy=None)`. Without a `config`, it verifies no token, so
protected routes refuse every caller. `auth_policy` is your extra rule on every route
without `auth=False`: `check(spec, request, policy)`, `def` or `async def`. It raises `PermissionDeniedError` to refuse.



| `AuthConfig` field | Default | Effect |
| --- | --- | --- |
| `jwt`, `user_model` | Required | A `JWTConfig`, and the stored model that is read by primary key. |
| `subject_claim` | `"sub"` | The claim with the user ID, read by the type of the key of `user_model`. |
| `token_type` | `"access"` | The required `type` claim, so a refresh token is refused. |
| `active_field` | `"is_active"` | A false value refuses the user. `None`, or a missing field, checks nothing. |
| `tenant_claim` | `None` | The claim that names the tenant. |
| `external_user` | `None` | Function from a `VerifiedIdentity` to your user, for tokens of an MCP server with `auth=`. See [Serve remote MCP clients](../03-guides/06-remote-mcp.md). |



`Stackemic(plugins=[Auth(...)])` covers every route. `Stack(Model, plugins=[Auth(...)])`
covers one stack: the other stacks then verify no token.

`auth_policy` runs after `Auth` reads the token and before the identity and permission checks,
which it cannot remove. Without a valid token, `request.state.user` is `None` there.



| `JWTConfig` field | Default | Effect |
| --- | --- | --- |
| `secret_key` | Required | Minimum bytes: 32 for `HS256`, 48 for `HS384`, 64 for `HS512`. |
| `algorithm` | `"HS256"` | `HS256`, `HS384`, or `HS512` only. |
| `access_token_expire_minutes` | `30` | Lifetime of new access tokens. |
| `refresh_token_expire_days` | `7` | Lifetime of new refresh tokens. |
| `issuer`, `audience: list[str]` | `None` | Added to new tokens, and required in verified ones. |



The primary key column of `user_model` decides how the claim is read. A claim that does not
fit the key resolves no user, so the request is anonymous:



| Key column | Accepted claim | Example |
| --- | --- | --- |
| Integer | The number without leading zeros, spaces, or a `+` sign | `"7"` selects `7`; `"007"` selects no user |
| Text | The exact text | `"007"` and `"7"` are two different users |
| UUID | The text of the UUID | `"0f8fad5b-d9cb-469f-a165-70867728950e"` |



Create the token with `{"sub": str(user.id)}` for each of these keys.

`AuthConfig.from_mapping(raw, available_models=[User])` and `JWTConfig.from_mapping(raw)`
build the settings from mappings. `raw["user_model"]` is a class, model name, table, or
route, and is optional with one model.

A token from another issuer needs your secret and the claims `sub` (a string, or your
`subject_claim`), `type`, `tv` (the user's `token_version`, else `0`), `exp`, `iat`, and
`iss` or `aud` when you set them. A token with `aud` is refused when you set no `audience`.

## Roles

`Access` declares permissions and roles. A user holds names in a role table, and a role
name grants all its permissions. In `app.py`, replace `User` with:

```python
from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship
from stackemic.access import Access
from stackemic.plugins.auth import BaseUser, BaseUserRole, assign_user_roles

access = Access(
    permissions=("reports.read", "reports.write"),
    roles={"editor": ("reports.read", "reports.write")},
    requires={"reports.write": ("reports.read",)},
)

class UserRole(BaseUserRole):  # one row for each name that a user holds
    __tablename__ = "user_roles"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))

class User(BaseUser):
    __tablename__ = "users"
    email: Mapped[str] = mapped_column(String(255), unique=True)
    roles: Mapped[list[UserRole]] = relationship(
        "UserRole", lazy="selectin", cascade="all, delete-orphan"
    )
```

Pass `access=access` to `Stackemic`, and register `Stack(User)` and `Stack(UserRole)`.
Give a user its names:

```python
user = User(email="ada@example.com", hashed_password="")
assign_user_roles(user, ["editor"], access=access, model=UserRole)
print(user.granted, sorted(access.permissions_of(user)))
# ('editor',) ['reports.read', 'reports.write']
```

`assign_user_roles` replaces all the names of the user. It raises `AccessError` for an
empty list, an unknown name (`'ghost', which this application does not declare`), or a
missing requirement (`'reports.write' needs reports.read`).

`BaseUser` sets an integer `id`, `created_at`, and `updated_at`. It requires `email`
(unique only if you declare it) and `hashed_password` (never serialized).

`is_active`,
`is_superuser`, and `token_version` default to `True`, `False`, and `0`.
`set_password(password)` stores the hash and raises `token_version`;
`verify_password(password)` checks it.

Without `BaseUser`, declare a `granted` property, like `app.py`. Declare `user_id` with its
`ForeignKey` as above.

### Choose the user id

`BaseUser`, `BaseUserRole`, and `BaseAPIKey` use integer ids. Declare another type in your
subclass, and give each `user_id` the same type:

```python
from uuid import UUID

from stackemic.plugins.auth import BaseAPIKey, BaseUser

class User(BaseUser):
    __tablename__ = "users"
    id: UUID

class APIKey(BaseAPIKey):
    __tablename__ = "api_keys"
    user_id: UUID
```

To take the id of your app base model, name it first: `class User(AppModel, BaseUser)`. The other
id forms are in [Models and Fields](../04-basics/01-models-and-fields.md).

## Credentials of coding agents

`stackemic mcp setup` asks the plugin for a credential that acts as one active user: the user that
`--user` names (by email, or by primary key when the user model has no email), or the only active
one. The agent can do what this user can do, so choose a user with the rights that the agent needs.



| Property | Value |
| --- | --- |
| Life | 365 days |
| Stored | A file with mode 600; the agent entry holds only its path |
| Revoked by | A password change of the user, or a deactivated account |
| Not revoked by | `stackemic mcp remove`, which deletes the file only |



An application with tenants or its own token type gives the server a `credential=` function
instead.

## Verify

This sends seven tokens to the `admin` route:

```python title="verify.py"
from datetime import timedelta

from app import api, jwt_config
from stackemic.plugins.auth.providers import JWTProvider
from stackemic.tooling.testing.helpers import LifespanTestClient

provider = JWTProvider(jwt_config)

def token(subject, **options):
    return provider.create_access_token({"sub": subject}, token_version=0, **options)

cases = {
    "not a JWT": "not-a-jwt",
    "admin": token("2"),
    "disabled user": token("3"),
    "unknown user": token("999"),
    "expired": token("2", expires_delta=timedelta(seconds=-1)),
    "refresh token": provider.create_refresh_token({"sub": "2"}, token_version=0),
    "old version": provider.create_access_token({"sub": "2"}, token_version=1),
}

with LifespanTestClient(api.app, raise_server_exceptions=False) as client:
    statuses = []
    for case, value in cases.items():
        headers = {"Authorization": f"Bearer {value}"}
        response = client.get("/api/users/admin", headers=headers)
        body = response.json()
        print(f"{case:14} {response.status_code}  {body.get('name') or body['detail']['message']}")
        statuses.append(response.status_code)

assert statuses == [403, 200, 403, 403, 403, 403, 403]
print("verified")
```

```bash
uv run python verify.py
```

```text
not a JWT      403  Authentication required
admin          200  Admin
disabled user  403  Authentication required
unknown user   403  Authentication required
expired        403  Authentication required
refresh token  403  Authentication required
old version    403  Authentication required
verified
```

## Log users in

`OAuth2PasswordFlow` checks a password and returns tokens. Start
from `app.py` with the models of "Roles and permissions". Replace `Users`, `api` and `app`:

```python
from sqlalchemy import or_
from stackemic import POST, Session
from stackemic.errors import StackemicError
from stackemic.plugins.auth import AuthError, OAuth2PasswordFlow, current_user
from stackemic.plugins.auth.providers import JWTProvider

provider = JWTProvider(jwt_config)

async def load_user(value):  # login passes the username, refresh passes the user id
    return Session.query(User).filter(or_(User.email == value, User.id == value)).first()

flow = OAuth2PasswordFlow(user_loader=load_user)

def auth_errors(exc, route_spec):  # give auth errors their own status, not 500
    if isinstance(exc, AuthError):
        return StackemicError(exc.message, status=exc.status_code, code=exc.error_code)

class Accounts(Stack(BaseModel)):
    @POST("signup", auth=False)
    def signup(self, email: str, password: str):
        user = User(email=email)
        user.set_password(password)
        assign_user_roles(user, ["reports.read"], access=access, model=UserRole)
        Session.add(user)
        Session.commit()

    @POST("token", auth=False)
    async def token(self, username: str, password: str):  # declare the form fields
        return await flow.authenticate(self.request, provider)

    @POST("refresh", auth=False)
    async def refresh(self, refresh_token: str):
        return await flow.refresh(self.request, provider)

    @GET("reports", permissions=["reports.read"])
    def reports(self):
        return {"reader": current_user.email}

api = Stackemic(
    "accounts",
    stacks=[Accounts, Stack(User), Stack(UserRole)],
    access=access,
    database=SQLite(":memory:"),
    prefix="/api",
    plugins=[Auth(AuthConfig(jwt=jwt_config, user_model=User))],
    error_mapper=auth_errors,
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
)
app = api.app
```

```python title="try_login.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

ada = {"email": "ada@example.com", "password": "correct-horse"}

def form(**fields):  # sends multipart/form-data
    return {name: (None, value) for name, value in fields.items()}

with LifespanTestClient(api.app, raise_server_exceptions=False) as client:
    client.post("/api/accounts/signup", json=ada)
    for password in ("wrong", ada["password"]):
        login = form(username=ada["email"], password=password)
        response = client.post("/api/accounts/token", files=login)
        tokens = response.json()
        print(response.status_code, tokens.get("detail", {}).get("message") or list(tokens))
    bearer = {"Authorization": f"Bearer {tokens['access_token']}"}
    print(client.get("/api/accounts/reports", headers=bearer).json())
    again = form(refresh_token=tokens["refresh_token"])
    print(list(client.post("/api/accounts/refresh", files=again).json()))
```

```text
401 Invalid username or password
201 ['access_token', 'token_type', 'refresh_token', 'expires_in']
{'reader': 'ada@example.com'}
['access_token', 'token_type', 'expires_in']
```

Clients send `token` and `refresh` as `multipart/form-data` (`curl -F`). A user model
without `BaseUser` needs `id` and `verify_password(password)`.



| `OAuth2PasswordFlow` | What it does |
| --- | --- |
| `user_loader` | Required `async def`. Returns the user, or `None`. |
| `token_url="/auth/token"`, `scopes=None` | OpenAPI URL; allowed scopes for the `scope` claim, which `Auth` does not check. |
| `await authenticate(request, jwt_provider, include_refresh_token=True)` | Reads `username`, `password`, `grant_type`, `scope`. Returns tokens. |
| `await refresh(request, jwt_provider)` | Reads `refresh_token`. Returns an access token only, without `scope`. Refuses an inactive user and a revoked token. |



The flow and `APIKeyProvider` have `get_openapi_security_scheme()`.

`JWTProvider(jwt_config)` also works alone:

```python
provider.create_access_token(data, expires_delta=None, token_version=0)  # required
provider.create_refresh_token(data, expires_delta=None, token_version=0)
provider.create_token(user_id, token_version=0)  # sets sub; takes more claims
provider.verify_token(token, token_type="access")  # claims, or None
provider.decode_token(token)        # signature check only, not proof of identity
provider.get_token_expiry(token)    # datetime or None, same weak check
```

## Revoke a user's tokens

A token works only while its `tv` claim equals the `token_version` stored on the user. To
sign a user out everywhere, raise it:

```python
user.token_version += 1        # or user.set_password(new_password)
Session.commit()
```

A custom user model needs its own `token_version` field. Without one, the version is always
`0`, and tokens end only at expiry.

An existing user table without the column needs a revision
([Schema Lifecycle](../09-operate/05-schema-lifecycle.md)). Without `alembic.ini`, first run
`uv run stackemic migrate init --app app:api`.

```bash
uv run alembic revision --autogenerate -m "add token_version"
uv run alembic upgrade heads
```

It adds `token_version INTEGER NOT NULL DEFAULT 0`, so held tokens stay valid. Commit it
before you deploy. Development start only warns about the difference.

- Production **without** the revision starts, and user queries fail.
- Production with the revision **not applied** refuses to start: `schema_not_ready`.

## Accept API keys

`Auth` accepts bearer tokens only. For scripts and services, check an API key in the route
with `APIKeyProvider`. Add to the login application, above `Accounts`:

```python
from stackemic.errors import PermissionDeniedError
from stackemic.plugins.auth import APIKeyProvider, BaseAPIKey, generate_api_key

class APIKey(BaseAPIKey):
    __tablename__ = "api_keys"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    user: Mapped[User] = relationship(User, lazy="joined")  # the provider returns it

async def load_key(locator):  # one indexed row, never a scan
    return Session.query(APIKey).filter(APIKey.key_locator == locator).first()

keys = APIKeyProvider(key_loader=load_key)
```

Add `Stack(APIKey)` to `stacks`, and these routes to `Accounts`:

```python
    @POST("new-key")  # a signed-in user creates a key
    def new_key(self):
        raw_key = generate_api_key()
        key = APIKey(name="ci", user_id=current_user.id)
        key.set_key(raw_key)  # stores a salted hash, not the key
        Session.add(key)
        Session.commit()
        return {"key": raw_key}  # show it once

    @GET("whoami", auth=False)  # no bearer token: the route checks the key
    async def whoami(self):
        user = await keys.authenticate(self.request)
        if user is None:
            raise PermissionDeniedError("Invalid API key")
        return {"email": user.email}
```

At the end of the `with` block of `try_login.py`:

```python
    key = client.post("/api/accounts/new-key", headers=bearer).json()["key"]
    for value in (key, "sk_wrong"):
        response = client.get("/api/accounts/whoami", headers={"X-API-Key": value})
        print(response.status_code, list(response.json()))
```

```text
200 ['email']
403 ['detail']
```

A key is `sk_`, 16 hex characters, `_`, then a secret.



| API key member | What it does |
| --- | --- |
| `APIKeyProvider(key_loader, header_name="X-API-Key", scheme_name="apiKey")` | `key_loader` is an `async def` from locator to one row, or `None`. |
| `await keys.authenticate(request)` | The key's `user`, or `None` for a bad, inactive, or expired key, or inactive owner. |
| `keys.extract_key(request)` | The raw key, unchecked. |
| `BaseAPIKey.name`, `user_id`, `is_active`, `expires_at` | Declare `user_id` with a `ForeignKey`, and declare `user`. No expiry by default. |
| `BaseAPIKey.last_used_at` | Set by `authenticate`. Commit the session to keep it. |
| `set_key(raw_key)`, `verify_key(raw_key)`, `is_valid()` | Store; check the key; check active and not expired. `set_key` raises `ValueError` for a key not from `generate_api_key()`. |



## Separate tenants

With `tenant_claim` and a `__tenant_key__` column, a request reads and writes only the
rows of the tenant in its token. Add to the first `app.py`, above `api`:

```python
from stackemic import POST, Session

class Note(Stack(BaseModel)):
    __tablename__ = "notes"
    __tenant_key__ = "tenant_id"  # the column that separates tenants
    tenant_id: str
    text: str

    @POST("add")
    def add(self, text: str):
        Session.add(Note(text=text))  # Stackemic fills tenant_id
        Session.commit()
        return {"ok": True}

    @GET("all")
    def all(self):
        return [note.text for note in Session.query(Note).all()]
```

In `api`, set `stacks=[Users, Note]` and add `tenant_claim="org"` to `AuthConfig`.

```python title="tenants.py"
from app import api, jwt_config
from stackemic.plugins.auth.providers import JWTProvider
from stackemic.tooling.testing.helpers import LifespanTestClient

def bearer(**claims):
    data = {"sub": "1", **claims}
    token = JWTProvider(jwt_config).create_access_token(data, token_version=0)
    return {"Authorization": f"Bearer {token}"}

with LifespanTestClient(api.app) as client:
    client.post("/api/notes/add", json={"text": "plan A"}, headers=bearer(org="acme"))
    client.post("/api/notes/add", json={"text": "plan B"}, headers=bearer(org="globex"))
    for claims in ({"org": "acme"}, {"org": "globex"}, {}):
        response = client.get("/api/notes/all", headers=bearer(**claims))
        print(claims, response.status_code, response.json() if response.is_success else "refused")
```

```text
{'org': 'acme'} 200 ['plan A']
{'org': 'globex'} 200 ['plan B']
{} 403 refused
```

A model without `__tenant_key__` is shared by all tenants. The filter covers ORM queries,
and raw SQL is refused: see [Endpoint Context](../04-basics/07-endpoint-context.md).

## Hash passwords and create secrets

```python
from stackemic.plugins.auth import hash_password, verify_password

stored = hash_password("correct-horse")           # bcrypt, 12 rounds
assert verify_password("correct-horse", stored)
# Over 72 bytes: hash_password raises ValueError, verify_password is False
```

Reject longer passwords in your signup form.

The package also has `needs_rehash(hashed)` (not bcrypt with 12 rounds),
`generate_secret_key(length=32)`, `generate_api_key()`, and `constant_time_compare(a, b)`.

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| `403` `Authentication required` | No, bad, expired, refresh, or revoked token; unknown or inactive user; missing tenant claim. | Send a current access token in `Authorization: Bearer`. |
| A user without the permission gets `200` | `auth="name"`, `auth=["name"]`, and `WEBSOCKET(auth="name")` only check sign-in. | Use `permissions=[...]`, or `auth={"permissions": [...]}` on a WebSocket. |
| `needs permission 'x', which Stackemic(access=...) does not declare` | A route names an unknown permission. | Add it to `Access(permissions=...)`. |
| `500` on login, refresh, or `current_user` | A route raised an `AuthError` subclass. | Add an `error_mapper` (see "Log users in"). |
| `415` `unsupported_media_type` on login | The body is `application/x-www-form-urlencoded`. | Send `multipart/form-data`. |
| `422` `Unknown body fields.` on login | A form field that the route does not declare. | Add it as a parameter, also `grant_type`. |
| ``must expose a `user` attribute`` (`TypeError`) | The key model has no `user` relationship. | Declare it. |



`Auth` reads no cookie or query token. Login throttling, refresh rotation, and secret
storage are your application's job.

The package's exceptions subclass `AuthError` (`message`, `status_code`, `error_code`,
`details`, `to_dict()`). `error_code` is the class name in snake case.

- `401`: `InvalidCredentials`, `InvalidToken` (refresh), `AuthenticationRequired`,
  `TokenExpired` and `APIKeyInvalid` (your code raises these).
- `403`: `AccountDisabled` (login), `PermissionDenied` (your code).

Next: [Security](../09-operate/02-security.md) (live server) and
[Policies](../06-capabilities/06-request-policies.md) (other route policies).
