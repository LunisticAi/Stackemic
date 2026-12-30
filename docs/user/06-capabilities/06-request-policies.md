# Policies

A policy decides what happens around an endpoint: who may call it, how often, and what runs before and after it.
Use permissions to protect routes and callbacks to add checks.
Every route requires a signed-in caller unless you open it.

```python title="app.py"
from types import SimpleNamespace

from stackemic import GET, POST, BaseModel, Stack, Stackemic
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.errors import PermissionDeniedError

access = Access(
    permissions=("reports.read", "reports.publish"),
    roles={"analyst": ("reports.read",), "editor": ("reports.read", "reports.publish")},
    requires={"reports.publish": ("reports.read",)},
)

def identify(spec, request, config):
    role = request.headers.get("x-demo-role")  # demo only: any client can send it
    if role is None:
        raise PermissionDeniedError("Authentication required")
    request.state.user = SimpleNamespace(id=role, granted=(role,))

class Reports(Stack(BaseModel)):
    @GET(auth=False)
    def status(self):
        return {"ok": True}

    @GET(permissions=["reports.read"])
    def latest(self):
        return {"report": "weekly"}

    @POST(permissions=["reports.publish"])
    def publish(self):
        return {"published": True}

api = Stackemic(
    "reports",
    stacks=[Reports],
    database=SQLite(":memory:"),
    access=access,
    auth_policy=identify,
)
```

```python title="call.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    for method, path, role in [
        ("GET", "/reports/status", None),
        ("GET", "/reports/latest", None),
        ("GET", "/reports/latest", "analyst"),
        ("POST", "/reports/publish", "analyst"),
        ("POST", "/reports/publish", "editor"),
    ]:
        headers = {"x-demo-role": role} if role else {}
        reply = client.request(method, path, headers=headers)
        print(method, path, role, reply.status_code)
```

```text
GET /reports/status None 200
GET /reports/latest None 403
GET /reports/latest analyst 200
POST /reports/publish analyst 403
POST /reports/publish editor 201
```

The refused publish answers:

```json
{"detail": {"code": "permission_denied",
  "message": "Missing required permission(s): ['reports.publish']",
  "http_method": "POST", "route": "/reports/publish", "method": "publish"}}
```

In production, verify a credential, never a role header: see
[Security](../09-operate/02-security.md).

## Require a permission

`Access` declares the names. A permission is one atomic name, a role is a set of permissions, and
`requires` says which permissions one permission needs. The caller object lists its names in `granted`.



| You write | Who passes |
| --- | --- |
| `permissions=["a", "b"]` | A caller with `a` or `b` |
| `auth="a"` or `auth=["a", "b"]` | The same, in the short form |
| `auth={"permissions": ["a", "b"], "require_all_permissions": True}` | A caller with both |
| `permissions=["admin"]` | A caller granted `admin`, which always exists |
| `auth=True` | Any signed-in caller |
| `auth=False` | Everyone |



- `is_superuser` on the caller passes every permission check.
- A name in `granted` that `access` does not declare grants nothing.
- A route that names an undeclared permission stops the application at startup with `AccessError`.
- Route `permissions=` replaces the class list; it does not add to it.

Name the permissions in one place. A decorator with permissions in both `auth=` and
`permissions=` raises `ValueError`. `WEBSOCKET` has no `permissions=`: write `auth=`.

## Identify the caller

`auth_policy(spec, request, config)` runs for each route that has auth enabled. It may be `async def`. On an MCP server with `access="required"`, it can also run for each HTTP request of the session: see [FastMCP](../08-adapters/03-fastmcp.md).
Set `request.state.user`, or raise to refuse.

> **Without the `Auth` plugin, your callback must raise when there is no caller.** If it returns and sets
> no user, the call passes, even on a route with `permissions=`.

With the `Auth` plugin ([Auth](../07-plugins/02-auth.md)), a protected route refuses a caller with
no verified identity, whatever your callback does.

`request_transport(request)` says how the call arrived. Add to `app.py`:

```python
from stackemic import request_transport

def refuse_browser_calls(spec, request, config):  # auth_policy=refuse_browser_calls
    if request_transport(request) in ("http", "websocket"):
        raise PermissionDeniedError("Not served on this port")
```



| Value | Call |
| --- | --- |
| `"http"`, `"websocket"` | ASGI request |
| `"mcp"` | MCP tool, resource or prompt |
| `"cli"` | Generated CLI or installed runtime |
| `"peer"` | Node network call; `request.state.user` is a `PeerPrincipal` |
| `"in_process"` | `api.stack(...)`, `api.astack(...)`, a durable job, a network task; `request` can be `None` |
| `"unknown"` | A custom adapter that sets no `transport` |



With it, `GET /reports/latest` over HTTP answers `403 Not served on this port`; `status` stays public.

An in-process call has no headers. Name its caller with `api.stack(Reports, principal=user)`. Your callback
and the `Auth` plugin keep `user` as `request.state.user`. No call inherits the identity of the request that makes it.

## Share a policy across a stack

Class variables apply to every route of the class that sets them:

```python
class Reports(Stack(BaseModel)):
    __auth__ = {"permissions": ["reports.read"]}
    __rate_limit__ = "120/min"  # needs a limiter

    @GET
    def latest(self):  # reports.read, 120/min
        return {"report": "weekly"}

    @GET(auth=False)
    def status(self):  # public, 120/min
        return {"ok": True}
```



| Class variable | Values |
| --- | --- |
| `__auth__` | `False`, `True`, a permission name, a list of names, or a mapping (`enabled`, `required`, `permissions`, `require_all_permissions`) |
| `__rate_limit__` | `"10/min"`, `False`, or a mapping such as `{"limit": "10/min"}` |
| `__validation__`, `__events__`, `__audit__` | `True`, `False`, or a mapping (`__validation__`: see below) |
| `__resilience__` | `True`, `False`, or a mapping (`timeout_seconds`, `max_concurrency`, `enabled`) |
| `__policies__` | Several at once: `{"rate_limit": "60/min", "resilience": {"timeout_seconds": 5}}` |



Each layer overrides the layers to its left, key by key:

```text
application and  ──▶ class variables ──▶ class variables of  ──▶ endpoint
plugin defaults      of the model        the Stack(...)          options
(policy_defaults,                        subclass
Auth plugin)
```

The form of an auth value decides what it changes:



| Value of `__auth__` or `auth=` | Result for the route |
| --- | --- |
| `True` | Always requires sign-in |
| `"reports.read"` or `["reports.read", "admin"]` | Always requires sign-in and one of the permissions |
| `{"required": False}` or another mapping | Changes only the keys that it has; the other keys come from the layers to the left |
| `False` | No auth check. In a merged application, an auth policy that the root author writes still applies |



So a stack with `__auth__ = True` closes its routes also when its model or the application defaults
have `"required": False`.

- A route that a `Stack(...)` subclass declares reads the variables of the primary model, then those
  of the stack class. `__route__` changes only the path, not this order.
- A route that a model declares reads the variables of that model only.
- Private methods of a stack use the same order for `__resilience__`.
- A subclass overrides its base class. In one class, `__auth__` and the other single variables
  override the same key of `__policies__`.

With the `Auth` plugin, this stack is public:

```python
class Canvas(BaseModel):
    __tablename__ = "canvases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

class Canvases(Stack(Canvas)):
    __auth__ = {"required": False}

    def get(self) -> list[int]:  # GET /canvases, no token needed
        return [canvas.id for canvas in Session.query(Canvas).all()]
```

### In a merged application

The `auth`, `validation`, and `rate_limit` entries that the root author writes in `policy_defaults`
come last and can only add restrictions. The built-in default does not: a child route with
`auth=False` stays public. When the root and the child route both name permissions, the caller must
meet both requirements:



| Root `policy_defaults` | Child route | A caller passes with |
| --- | --- | --- |
| `{"auth": {"permissions": ["host.use"]}}` | `permissions=["reports.read"]` | `host.use` and `reports.read` |
| `{"auth": {"permissions": ["host.use"]}}` | No permission | `host.use` |



See [Application Composition](../05-composition/06-application-composition.md).

## Set one endpoint



| Decorator option | Values | To turn the policy off |
| --- | --- | --- |
| `permissions` | List of names | |
| `auth` | `True`, `False`, mapping | `auth=False` |
| `rate_limit` | String such as `"30/min"` | `policies={"rate_limit": False}` (`rate_limit=False` is ignored) |
| `validation` | `True` (default), `False` | `validation=False` (`__validation__ = False` has no effect) |
| `events` | `True`, `False` | `events=False` |
| `audit` | `True`, `False` | Stores a route flag only |
| `resilience` | `True`, `False`, mapping | `resilience=False` |
| `idempotency` | `True`, `False`, mapping | See [Idempotency](../07-plugins/05-idempotency.md) |
| `policies` | `{name: value or mapping}` | |



`audit=True` records nothing. Call `self.audit.log_create(...)` and its siblings from the
`Audit` plugin ([Audit](../07-plugins/01-audit.md)). CLI and MCP can set their own `access` per
endpoint: [Endpoint projections](../10-reference/13-endpoint-projections.md).

## Run your code around each call

Pass callbacks to `Stackemic(...)`, or subclass `PolicyPlugin` for your own policy. Add to `app.py`:

```python
from stackemic.core.execution.policies import PolicyPlugin

def on_event(stage, spec, payload):
    print(stage, spec.method_name, payload)

class Tag(PolicyPlugin):
    name = "tag"

    def before(self, context, config):
        return {"x-tag": config["value"]}  # response headers

# in Reports
    @GET(auth=False, policies={"tag": {"value": "v1"}})
    def tagged(self):
        return {"ok": True}

# in Stackemic(...)
    events_policy=on_event,
    policy_plugins=[Tag()],
```

`client.get("/reports/tagged")` prints these lines, and the reply has the header `x-tag: v1`:

```text
pre tagged {}
post tagged {'ok': True}
```



| `Stackemic(...)` argument | Signature or value | Refuse with |
| --- | --- | --- |
| `auth_policy` | `(spec, request, config)` | `PermissionDeniedError` |
| `rate_limit_policy` | `(spec, request, config) -> headers or None` | `RateLimitError`, see [Rate Limiting](07-rate-limiting.md) |
| `validation_policy` | `(spec, payload, request, config)` | `ValidationError` |
| `events_policy` | `(stage, spec, payload)`; stage `pre`, `post` or `error` | Observes only |
| `policy_plugins` | List of `PolicyPlugin` | Raise from a hook |
| `policy_defaults` | `{name: value or mapping}` for all routes | |
| `access` | `Access(...)` | |



- `events_policy` turns events on for every route. Without it, `events=True` does nothing.
- A plugin runs only on routes that have a policy of its `name` (decorator, class or `policy_defaults`).
- Plugin hooks are `before`, `after`, `on_error` and `finalize`, each `(context, config)`. Set
  `identity = True` for a plugin that establishes the caller.

## Know the order

A request goes down this chain, and a refusal stops it:

```text
auth ────────────────▶ 403
  ▼
rate limit ──────────▶ 429
  ▼
validation_policy ───▶ 422
  ▼
your policy plugins
  ▼
events "pre" ▶ endpoint ▶ events "post"
                  │ raises
                  ▼
            events "error"
```

The `error` stage also receives `auth` and limiter refusals.

Input of the wrong type runs only `auth`: a refused caller gets the auth error without field details. An
admitted caller gets `422`, and no rate limit or event counts the call.

## Fix a refused or failing call



| You see | Why | Do this |
| --- | --- | --- |
| `403 permission_denied`, `Authentication required` | No caller on a protected route | Sign in, or `auth=False` |
| `403`, `Missing required permission(s): [...]` | `granted` lacks the permission | Grant the permission or a role that has it |
| `AccessError ... does not declare` at startup | Unknown permission in a route | Add it to `Access` |
| A protected route answers `200` with no user | `auth_policy` returned without raising | Raise `PermissionDeniedError` |
| `422 validation_failed` | `validation_policy` or the endpoint refused | Correct the input |
| `422 request_validation_failed` | Wrong input type | Correct the input |
| `500 internal_error` | `validation_policy` raised another error, also `ValueError` or `TypeError` | Raise `ValidationError` |
| `500 internal_error` (`events_policy_failed` in `dev` mode), logs `Events policy listener failed` | `events_policy` raised in `pre` or `post` | Catch errors in the listener |
| A rate limit that never applies | No limiter | [Rate Limiting](07-rate-limiting.md) |



An error in the `error` stage is only logged.

## Next steps

- [Security](../09-operate/02-security.md): verified identity for production.
- [Route Resilience](08-route-resilience.md): deadlines and concurrency.
