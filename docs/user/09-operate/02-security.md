# Auth And Security

Apps are fail-closed on HTTP and WebSocket endpoints: anonymous requests are refused by default.
Use this page to let the right callers in and to limit what a request can do.

## Protect a route with a token

The `Auth` plugin verifies a JWT bearer token and loads the active user from your database. It
then checks the permission that the route names.

```text
GET /api/items/admin   no token       403 Authentication required
                       member token   403 Missing required permission(s): ['admin']
                       admin token    200 {'ok': True}
```

```bash
uv init --python 3.12
uv add 'stackemic[starlette]' stackemic-auth
uv add --dev httpx2  # for the in-process test client
```

```python title="app.py"
from stackemic import GET, BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.providers import JWTConfig

class Item(BaseModel):  # the user table; Auth and the seeds need the model class
    __tablename__ = "items"
    id: int
    name: str
    role: str
    is_active: bool

    @property
    def granted(self) -> tuple[str, ...]:  # the names that the user holds
        return (self.role,)

class ItemStack(Stack(Item)):
    @GET("admin", permissions=["admin"])
    def admin_dashboard(self):
        return {"ok": True}

    @GET("health", auth=False)  # public
    def health(self):
        return {"ok": True}

jwt_config = JWTConfig(secret_key="local-only-secret-local-only-secret-1234")

api = Stackemic(
    "items-api",
    stacks=[ItemStack],
    database=SQLite("items.db"),
    prefix="/api",
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    plugins=[Auth(AuthConfig(jwt=jwt_config, user_model=Item))],
    seeds={Item: [
        {"id": 1, "name": "Member", "role": "member", "is_active": True},
        {"id": 2, "name": "Admin", "role": "admin", "is_active": True},
    ]},
    seed_profile="local-auth",
    seed_on_startup=False,
)
app = api.app
```

The secret is for this local demo only. In a deployment, read it from a secret store.

## Create the tables and two users

Save next to `app.py`. It adds the users and prints their tokens:

```python title="seed_local_users.py"
from app import api, jwt_config
from stackemic.plugins.auth.providers import JWTProvider

api.apply_seeds(profile="local-auth")
provider = JWTProvider(jwt_config)
for name, user_id in (("MEMBER_TOKEN", "1"), ("ADMIN_TOKEN", "2")):
    # A new user has token_version 0.
    token = provider.create_access_token({"sub": user_id}, token_version=0)
    print(f"export {name}={token}")
```

```bash
uv run stackemic migrate init --app app:app
uv run stackemic run app:app          # creates items.db; press Ctrl-C after startup
uv run alembic revision --autogenerate -m "initial schema"
uv run alembic stamp heads            # items.db already has the tables
printf '\n.local-auth.env\n' >> .git/info/exclude   # keep tokens out of Git
uv run python seed_local_users.py > .local-auth.env
. ./.local-auth.env
```

Without `stamp heads`, the next start fails with `table ... already exists`. Run the seed script
once: a second run raises `RuntimeError` for the duplicate keys and rolls back.

## Check who gets in

```python title="check.py"
import os

from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

tokens = {"none": None, "forged": "not-a-jwt",
          "member": os.environ["MEMBER_TOKEN"], "admin": os.environ["ADMIN_TOKEN"]}

with LifespanTestClient(api.app) as client:
    for who, token in tokens.items():
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = client.get("/api/items/admin", headers=headers)
        body = response.json()
        print(response.status_code, f"{who:6}", body.get("detail", {}).get("message", body))
```

`uv run python check.py` prints these lines between its log lines:

```text
403 none   Authentication required
403 forged Authentication required
403 member Missing required permission(s): ['admin']
200 admin  {'ok': True}
```

The role comes from the database user that the verified token names. A client cannot claim a
role in a header. Against a running server:

```bash
uv run stackemic run app:app --reload
# in a second terminal, after `. ./.local-auth.env`:
curl -H "Authorization: Bearer $ADMIN_TOKEN" http://127.0.0.1:8000/api/items/admin
```

```json
{"ok":true}
```

## Open a route or require a permission



| You write | Who gets in |
| --- | --- |
| `@GET` | Any signed-in, active user. |
| `@GET(auth=False)` | Everyone. |
| `@GET(permissions=["a", "b"])` | A user who holds `a` or `b`. |



Declare your own permissions and roles with `access=`. In `app.py`:

```python
from stackemic.access import Access

# a new route in ItemStack
@GET("list", permissions=["items.read"])
def names(self):
    return {"names": ["pen"]}

# a new argument of Stackemic(...)
access=Access(permissions=("items.read",), roles={"member": ("items.read",)}),
```

```python
# in check.py, inside the client block
for who in ("member", "admin"):
    response = client.get("/api/items/list", headers={"Authorization": f"Bearer {tokens[who]}"})
    body = response.json()
    print(response.status_code, f"{who:6}", body.get("detail", {}).get("message", body))
```

```text
200 member {'names': ['pen']}
403 admin  Missing required permission(s): ['items.read']
```

The role `admin` does not hold `items.read` here. All route forms, class defaults, and your own
check functions are in [Policies](../06-capabilities/06-request-policies.md).

## Send credentials

A request carries one credential, always in a header:

```http
Authorization: Bearer <token>
```

```http
X-API-Key: sk_<locator>_<secret>
```

`Auth` verifies the tokens that your application signs. It also accepts the tokens of an identity
provider with `external_issuers`, and API keys with `api_keys`: see [Auth](../07-plugins/02-auth.md).
For your own tokens:



| `JWTConfig.algorithm` | Minimum `secret_key` length |
| --- | --- |
| `HS256` (default) | 32 bytes |
| `HS384` | 48 bytes |
| `HS512` | 64 bytes |



No other algorithm is accepted for them. A short key raises
`ValueError: secret_key must be at least 32 bytes for HS256`.

API keys are off until you set `api_keys`. Store `key_locator` and `key_hash`, never the raw key. Use a
unique indexed locator, and reject shared api-key prefixes and candidate-list scans. Never accept a key
in a query string, and never ship one in a frontend.

## Let a browser frontend call the API

CORS is off by default. Add to `Stackemic(...)`, and keep `Auth`:

```python
    cors={"allow_origins": ["https://console.example"]},
```

A preflight (`OPTIONS`) from that origin answers `200` with these headers:

```http
access-control-allow-origin: https://console.example
access-control-allow-methods: GET, POST, PUT, PATCH, DELETE, OPTIONS
access-control-allow-headers: Authorization, Content-Type, X-Request-ID, X-API-Key, Idempotency-Key, Last-Event-ID, Mcp-Method, Mcp-Name, Mcp-Protocol-Version, Mcp-Session-Id
vary: Origin
```



| `cors` key | Default | Effect |
| --- | --- | --- |
| `allow_origins` | required | A non-empty list. `"*"` is refused. |
| `allow_credentials` | `False` | Allow cookies and other browser credentials. |
| `allow_methods` | The six methods above | Methods that a preflight allows. |
| `allow_headers` | The headers above | Request headers that a preflight allows. |
| `expose_headers` | `Content-Disposition`, `ETag`, `Location`, `Mcp-Session-Id`, `Retry-After`, `WWW-Authenticate`, `X-Request-ID` | Response headers that a page can read. |



A `cors` value that is not a dict raises `TypeError`. An empty origin list or `"*"` raises
`ValueError: CORS allow_origins must be a non-empty list and cannot contain '*'`.

These origins can also call the MCP servers of the application, unless a server sets its own
`allowed_origins`.

CORS only tells a browser which origins can read a response. It does not identify a caller.

## Security headers

Each HTTP response gets these headers. A header that the response already sets is kept. The
plugin sends no `Server` header.



| Header | Value |
| --- | --- |
| `X-Content-Type-Options` | `nosniff` |
| `Referrer-Policy` | `strict-origin-when-cross-origin` |
| `Permissions-Policy` | `geolocation=(), microphone=(), camera=()` |
| `X-Frame-Options` | `DENY` |
| `Cross-Origin-Opener-Policy` | `same-origin` |
| `Cross-Origin-Resource-Policy` | `cross-origin` when `cors` lists origins, else `same-origin` |
| `Content-Security-Policy` | `default-src 'self'; frame-ancestors 'none'; base-uri 'self'` |
| `Strict-Transport-Security` | `max-age=31536000; includeSubDomains` |



To change a value, replace the default plugin. In `app.py`, import `SecureHeaders` from
`stackemic` and add it to the list:

```python
    plugins=[
        Auth(AuthConfig(jwt=jwt_config, user_model=Item)),
        SecureHeaders({"cross_origin_resource_policy": "same-site"}),
    ],
```

```python
# in check.py, inside the client block
print(client.get("/api/items/health").headers["cross-origin-resource-policy"])
```

```text
same-site
```



| Option | Default | Values |
| --- | --- | --- |
| `enable_hsts` | `True` | `True` or `False` |
| `csp_policy` | The policy above | A CSP string, or `None` |
| `cross_origin_resource_policy` | From `cors` | `same-origin`, `same-site`, `cross-origin`, `None` |
| `cross_origin_opener_policy` | `same-origin` | `same-origin`, `same-origin-allow-popups`, `unsafe-none`, `None` |



`None` leaves the header out. An unknown option or policy value stops construction. To send none of
these headers, pass `disabled_plugins=[SecureHeaders()]`.

## Limit what a request can do

Add a public route with a small body limit to `ItemStack`, and import `POST`:

```python
    @POST("echo", auth=False, max_body_bytes=64)
    def echo(self, name: str, age: int = 0):
        return {"name": name, "age": age}
```

```python
# in check.py, inside the client block
for body in ({"name": "a" * 100}, {"name": "a", "age": "old"}):
    response = client.post("/api/items/echo", json=body)
    print(response.status_code, response.json()["detail"]["message"])
```

```text
413 Request body exceeds maximum size.
422 Request validation failed for 'age'.
```

Stackemic validates typed parameters with Pydantic (`TypeAdapter`); it does not guess types
from strings. Only `POST`, `PUT`, and `PATCH` can have a body: another method with a body gets
`422 body_not_allowed`.



| Setting | Default | Over the limit |
| --- | --- | --- |
| `max_body_bytes`, on `Stackemic` or a route | 1 MiB | `413 payload_too_large`, before parsing |
| `request_timeout_seconds`, on `Stackemic` | `30.0` | `503 request_timeout` |
| `resilience={"timeout_seconds": 5}` on a route | none | Replaces the application timeout, then `503 request_timeout` |
| `resilience={"max_concurrency": 4}` on a route | none | Calls wait. A call without a slot at its deadline gets `503 concurrency_limit_exceeded` |
| `rate_limit="10/min"` on a route | none | Needs `rate_limit_policy`; without one it does nothing |



A timeout rolls back the transaction. See
[Rate Limiting](../06-capabilities/07-rate-limiting.md) and
[Route Resilience](../06-capabilities/08-route-resilience.md).

## Keep data and errors private



| Risk | What to do |
| --- | --- |
| Tracebacks in error responses | `mode="dev"` shows them. Deploy in `prod` mode, or set `debug_errors=False`. |
| SQL injection, unknown sort fields | Use parameterized queries. Type sort values, for example `Literal["id", "-id"]`. See [Collection Endpoints](../06-capabilities/02-collection-endpoints.md). |
| Dangerous uploads | Call `validate_upload` before storage. It refuses SVG, HTML, XML, and JavaScript. See [File Uploads](../06-capabilities/03-file-uploads.md). |
| One tenant reads another | Give the model `__tenant_key__`; outside a request, use `tenant_scope("t1")`. See [Endpoint Context](../04-basics/07-endpoint-context.md). |
| Secrets that leak | Keep them out of URLs, logs, responses, and generated files. Stackemic shows credentials as `[REDACTED]` in the cases of [Transport context and endpoint errors](../04-basics/05-transport-context-and-errors.md). |
| Developer tools in production | Production profiles turn off DevTools and artifacts. See [Runtime Tools and DevTools](09-runtime-tools.md). |
| Local paths in development | The browser gets no `origin`. The route `/_stackemic/artifacts`, open only to a loopback client, returns `application.root`. |



To return `403` or `422` from your own code, raise `PermissionDeniedError` or `ValidationError`
from `stackemic.errors`.

## Remote MCP clients

`Stackemic(public_origin=...)` names the one address that remote clients use. Every route then
refuses another `Host` with `421`, and so does a server that listens on a loopback address.

```text
internet ──▶ proxy (MCP path + metadata path only) ──▶ api.fastmcp.public_app("shop")
                                                        no REST route, no runtime tool
```

A loopback address is not an identity, and a password change does not revoke a token of an external
identity provider. See [Serve remote MCP clients](../03-guides/06-remote-mcp.md).

## Installed FastMCP credential boundary

An installed MCP relay (`stackemic launch <app> mcp`) passes the calls of an MCP client to the
running application. It holds two credentials and never mixes them:

```text
caller-supplied application credentials ──▶ your auth policy
private runtime-control token           ──▶ the local runtime
```

The relay resolves a new runtime target only when the runtime refuses its current one. It
replaces only the runtime-control token. The old generation token remains invalid after a
restart, is removed before application dispatch, and never appears in results, errors, or logs.

If the server disappears or its authentication contract changes, reconnection fails closed. See
[Runtime Tools and DevTools](09-runtime-tools.md).

## Secrets of coding agents

| Secret | Where it is | Who can read it | How to stop it |
| --- | --- | --- | --- |
| Agent credential | `mcp-credentials/` in the Stackemic user data folder, mode 600 | Programs of your user | Change the password of the user or deactivate the account |
| Environment file | The path that you gave, mode 600 | Programs of your user | Change the secrets in it, then restart the app |
| Token of a deployed server | A variable of the environment that starts your agents | That environment and its programs | Revoke it in the deployed application |

> **Warning:** Mode 600 does not protect against programs of the same user. The coding agent is one
> of them, so give it an account with only the rights that it needs.

## Node network security

Nodes authenticate each other with Ed25519 keys: a node ID is a public key. The admin node
signs a certificate for each member with its permissions, optional tenant, and expiry.



| Network action | Who may do it |
| --- | --- |
| Call or stream an exposed route | A peer with a permission named in the route `permissions=` |
| Read and write replicated data | A permission of `Network.data_permissions` (default `admin`) |
| Run the routed jobs of an origin | An origin with a permission of `Network.job_permissions` and no tenant |
| Claim the jobs of a node | A permission of `Network.claim_permissions` |
| Open a service forward | A permission of `Service.permissions` |
| Hold a reserved lease | The network task permission, or one of `Network.lease_permissions` |
| Change roles, revoke a node | The admin node only |





| Protection | Rule |
| --- | --- |
| Invites | A ticket works once and expires. The admin stores only a hash of its secret. |
| Services | Targets must be loopback. A TCP forward is open to every local OS user; a Unix socket is not. |
| Revocation | Closes the connections of the node. Its signed changes that other members forward still apply: revoke those members too. |
| Before the hello | 16 KiB requests, one at a time, 5 seconds (15 for a join), 2 connections per node ID, 64 waiting at most. |
| After the hello | 32 requests and 64 open streams at once on one connection (a light session: `Network.light_stream_budget`). |
| Role changes | `stackemic network grant` stores a cut-off. Peers refuse the older certificates of that node, so a removed permission stops with the next replication round of each peer. The admin accepts such a certificate only to renew it and send heartbeats. |
| Names in a grant | A name that the access model does not declare grants nothing: a renewal issues the other permissions. A permission whose required permission is missing is not issued. |
| Gossip | 64 member records per heartbeat, 1024 known nodes at most. |
| Tenant nodes | See only their tenant's rows and blobs, plus blobs without a tenant. No table digests. |
| Relays | Traffic is encrypted end to end. Use `https://` relays in production to protect the metadata. |



### Browser keys

A browser light member (`IndexedDbMemberStore`) keeps the raw 32-byte secret key of its node in
IndexedDB. Any script of the page origin can read it. A non-extractable WebCrypto key cannot replace
it: the node key is the QUIC TLS identity, so the Iroh endpoint needs the raw key. Reduce the
exposure instead:

- Serve the client with a strict content security policy, on an isolated origin.
- Load no third-party scripts.
- Give browser roles a short `role_certificate_ttl_seconds`.
- Revoke the node when the person logs out.

### WebView host

Android and iOS keep the storage of a WebView in the sandbox of the app, so other apps cannot read
it. Every script of the page can read the raw key. The system can reclaim IndexedDB when the device
is low on space. Then the member joins again with a new invite.

A `MemberStore` on native secure storage keeps this contract:

- `load` returns the last complete saved state, or `null`.
- `save` replaces the whole state at once, and resolves only when the state is on disk.
- `clear` removes the state, also from backups.
- The item is bound to the device and is not synchronized (iOS: a `ThisDeviceOnly` accessibility
  class).
- `secretKey` stays a `Uint8Array` of 32 bytes, and no value appears in a log.

Such a store protects the key at rest only, because `load` gives the raw key to the page.

Keep the key directory private. See [Node Network](../06-capabilities/15-node-network.md) and
[Operate a Node Network](10-node-network.md).

## Trust model



| Decision | Rule |
| --- | --- |
| Which workspace code may run | `stackemic tool plan` needs a trusted project. Editor analysis imports project code only from a trusted project. |
| Which node may act | A node holds only the permissions of its certificate. |
| Which tenant owns a request | A certificate or a verified user sets the tenant. A client value cannot override it. |



```bash
stackemic trust add .      # also: trust remove PATH, trust list
```

The trusted paths are in `stackemic/trusted-workspaces.json` in your user config directory. See
[Use developer tools](../06-capabilities/13-developer-tools.md) for what runs without trust.
