# Endpoints

An endpoint is one operation that a caller can invoke, such as "create a user".
You write it as a method on a Stack class, and Stackemic builds the route, the
request checks, and the generated client methods from it.

```python title="app.py"
from stackemic import GET, PATCH, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import NotFoundError

class User(Stack(BaseModel)):
    __tablename__ = "users"

    name: str

    def get(self):
        return Session.query(User).all()

    def post(self, name):
        user = User(name=name)
        Session.add(user)
        Session.flush()
        return user

    @GET("by_id/{user_id}")
    def by_id(self, user_id: str):
        user = Session.get(User, user_id)
        if user is None:
            raise NotFoundError("User not found")
        return user

    @PATCH("rename/{user_id}")
    def rename(self, user_id: str, name: str):
        user = User.by_id(self, user_id=user_id)
        user.name = name
        return user

api = Stackemic(
    "users-app",
    stacks=[User],
    database=SQLite("users.db"),
    prefix="/api",
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    policy_defaults={"auth": {"enabled": False, "required": False}},  # public, for this demo
)
app = api.app
```

Call it without a server:

```python title="call.py"
from app import app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    created = client.post("/api/users", json={"name": "Ada"})
    user_id = created.json()["id"]
    print(created.status_code, created.json()["name"])
    renamed = client.patch(f"/api/users/rename/{user_id}", json={"name": "Grace"})
    print(renamed.status_code, renamed.json()["name"])
    print([user["name"] for user in client.get("/api/users").json()])
    missing = client.get("/api/users/by_id/nope")
    print(missing.status_code, missing.json()["detail"]["message"])
    print(client.post("/api/users", json={"name": 7}).status_code)
```

```text
201 Ada
200 Grace
['Grace']
404 User not found
422
```

`uv run python call.py` prints these lines, and log lines on standard error. To
serve the application, run `uv run stackemic run app:app`.

## Get a route from the method name

A method named after an HTTP verb becomes a route with no decorator. Other
public methods need a decorator to get a route.



| In the class | Route with `prefix="/api"` and table `users` | Default status |
| --- | --- | --- |
| `def get` | `GET /api/users` | 200 |
| `def post` | `POST /api/users` | 201 |
| `def put`, `def patch` | `PUT /api/users`, `PATCH /api/users` | 200 |
| `def delete` | `DELETE /api/users` | 204 or 200 |
| `@POST` on `complete` | `POST /api/users/complete` | 201 |
| `@GET("by_id/{user_id}")` | `GET /api/users/by_id/{user_id}` | 200 |



`DELETE` answers 204 when the method declares no response body and returns
`None`, `{}`, or `[]`. A file download answers 200. `response_status=` sets
another status.

Stackemic adds no route that you did not write, such as a bulk route, see
[Collection Endpoints](../06-capabilities/02-collection-endpoints.md). `BaseModel` already
gives each table `id`, `created_at`, and `updated_at`.

## Choose the kind of method



| Kind | How you declare it | Who calls it |
| --- | --- | --- |
| HTTP endpoint | Root verb name, or `@GET`, `@POST`, `@PATCH`, `@PUT`, `@DELETE`, `@OPTIONS`, `@TRACE`, `@UPDATE` (same as `@PUT`) | HTTP, CLI, MCP, clients |
| Event stream (SSE) | `@STREAM` with `@GET` or `@POST` | HTTP, CLI, MCP, clients |
| WebSocket | `@WEBSOCKET` or `@WS`, see [Streaming and WebSockets](../06-capabilities/09-streaming-and-websockets.md) | WebSocket clients |
| Private method | Public name, no decorator | Your endpoints |
| Durable job | `@job`, see [Durable Jobs](../06-capabilities/05-durable-jobs.md) | The job runner |
| Leased task | `@network`, see [Network tasks and leases](../06-capabilities/17-network-tasks-and-leases.md) | Stackemic |
| File watcher | `@watch`, see [Route Watcher](../06-capabilities/14-route-watcher.md) | The route watcher |



The names `get`, `post`, `put`, `patch`, and `delete` are always HTTP endpoints.
CLI and MCP publish all managed endpoints unless you select some, see
[Endpoint projections](../10-reference/13-endpoint-projections.md).

## Reuse logic with a private method

A private method runs in the caller's transaction, and no route, CLI command,
MCP tool, or client exposes it. Add to `User`, and import `POST`:

```python
    def normalize(self, name: str) -> str:
        return name.strip().title()

    @POST
    def register(self, name: str):
        return {"name": User.post(self, name=User.normalize(self, name)).name}
```

`POST /api/users/register` with `{"name": "  ada "}` answers 201:

```json
{"name": "Ada"}
```

Every endpoint and private method declares `self` first. `self` is the context
of the request, not a `User` row, and it is never part of the request. It
carries your services and runtime tools, see
[Endpoint Context](07-endpoint-context.md).

Methods that start with `_`, and `staticmethod`, `classmethod`, and `property`
members, are plain Python.

## Calling one endpoint from another

Call `Model.method(self, ...)` to share the session and the transaction. A
workflow that is not a table gets its own route-only Stack:

```python
class UserWorkflow(Stack(BaseModel)):
    __route__ = "users-workflow"

    @POST
    def register(self, name: str):
        user = User.post(self, name=name)
        return {"id": user.id, "name": user.name}

# in Stackemic(...): stacks=[User, UserWorkflow]
```

`POST /api/users-workflow/register` creates the user and answers 201. Commit and
rollback rules are in [Session and Database](03-session-and-database.md).

## Type and document the parameters

A parameter with the name of a model field takes the type of that field. Give a
type to every other parameter. Add to `User`:

```python
    @GET
    def search(self, q: str | None = None, limit: int = 20):
        """Find users by name.

        Args:
            q: Text that the name must contain.
            limit: Largest number of rows.
        """
        rows = Session.query(User)
        if q:
            rows = rows.filter(User.name.contains(q))
        return [user.name for user in rows.limit(limit)]
```

`GET /api/users/search?q=Ad` after the registration of Ada:

```json
["Ada"]
```



| You write, for a field `name: str` | Result |
| --- | --- |
| `name` | Inherits `str` and the field's `doc=` |
| `name: str` | Accepted: the annotation asserts the field type |
| `name: str \| None = None` | Accepted: `None` means "not sent" or "do not change" |
| `name: int`, `name: Any`, `name: str \| None` with no default | Application construction fails |



`Optional[T]`, `Mapped[T]`, `Annotated[T, ...]`, and forward references compare
as their plain types. Fields of other composed models do not restrict an
annotation, see [Hybrid Stacks](../05-composition/03-hybrid-stacks.md). Input checks
are in [Request Contracts](04-request-contracts.md).

The first line of the method docstring is the summary of the endpoint. Each
`Args:` entry, as `name: text` or `name (type): text`, documents one parameter;
the type in parentheses changes nothing. CLI help and MCP input schemas show
these texts.

The class docstring describes the whole Stack in client catalogs and CLI group
help. It does not set MCP server instructions.

## Stream events

Add to `User`, and import `STREAM`:

```python
    @STREAM
    @GET
    async def countdown(self):
        for left in (2, 1):
            yield {"left": left}
```

`GET /api/users/countdown` answers:

```text
data: {"left": 2}

data: {"left": 1}
```

## Start a service on first use

`autostart` names a service of `ctx` that has `start()` and, optionally,
`stop()`. Stackemic starts it before the first call that needs it. Add:

```python
class Worker:  # above User
    ready = False

    def start(self):
        self.ready = True

    def stop(self):
        self.ready = False
```

```python
    @POST(autostart="worker")  # in User
    def run(self):
        return {"worker_ready": self.ctx.worker.ready}

    # in Stackemic(...): ctx={"worker": Worker()}
```

`POST /api/users/run` answers:

```json
{"worker_ready": true}
```

Scopes, order, and failures are in
[Endpoint Decorators and Autostart](../10-reference/03-endpoint-decorators-and-autostart.md).

## Make a retry safe

With `idempotency=`, a repeated request with the same `Idempotency-Key` header
gets the first answer, and the method does not run again. Run
`uv add stackemic-idempotency`, then add:

```python
    # at the top: from stackemic.plugins.idempotency import Idempotency
    @POST(idempotency={"scope": "application"})  # in User
    def signup(self, name):
        return User.post(self, name=name)

    # in Stackemic(...): plugins=[Idempotency()]
```

Send the same request twice, in `call.py`:

```python
    for _ in range(2):  # inside the with block
        r = client.post("/api/users/signup", json={"name": "Zoe"}, headers={"Idempotency-Key": "k1"})
        print(r.status_code, r.json()["id"][:8])
```

Both answers hold the same row (your id differs):

```text
201 774d3187
201 774d3187
```

`idempotency=True` uses the scope `principal`, which needs a signed-in caller. A
mapping without `scope` uses `application`, see
[Idempotency](../07-plugins/05-idempotency.md).

## Set options on a decorator

A decorator takes a route string, then keyword options:
`@PATCH("rename/{user_id}", response_status=202)`.



| Option | Default | Effect |
| --- | --- | --- |
| route (first argument) | Method name | Path after the Stack path; `""` is the Stack path |
| `auth` | `None` | `False` is public, `True` requires a caller; a mapping can set `require_all_permissions` |
| `permissions` | `None` | List of names from `Stackemic(access=...)`; the caller needs one |
| `validation` | `True` | `False` skips your `validation_policy` callback; type checks stay |
| `rate_limit` | `None` | Limit such as `"10/min"`, see [Rate Limiting](../06-capabilities/07-rate-limiting.md) |
| `resilience` | `None` | `True` or a mapping, see [Route Resilience](../06-capabilities/08-route-resilience.md) |
| `idempotency` | `None` | `True` or a mapping; POST, PATCH, PUT, DELETE only |
| `events` | `None` | Turns the events policy on or off |
| `audit` | `None` | Audit setting of the route, see [Audit](../07-plugins/01-audit.md) |
| `policies` | `None` | Mapping of policy name to settings |
| `response_status` | By verb | Success status |
| `max_body_bytes` | Application limit (1 MiB) | Largest request body |
| `autostart` | `None` | Service name or list of names |
| `autostart_scope` | `"application"` | `root`, `application`, `tenant`, `workspace`, `principal` |
| `watcher`, `watchers` | `None` | Watched file or folder to read, see [Route Watcher](../06-capabilities/14-route-watcher.md) |
| `cache_ttl` | `None` | Metadata in the client artifact; it caches nothing. See [Cache](../07-plugins/03-caching.md) |
| `query` | `None` | Mapping kept as route metadata; the core does not read it |



Without `auth` settings, each route requires a signed-in caller. The permission
model is in [Policies](../06-capabilities/06-request-policies.md).

Documentation options override or add to the docstring:



| Option | Content |
| --- | --- |
| `summary`, `description` | Replace the docstring summary and body |
| `tags` | Tags in client catalogs; the OpenAPI document does not show them |
| `returns`, `examples`, `request_body_description`, `response_description`, `external_docs`, `deprecated` | Route metadata only: the OpenAPI document does not show them |
| `operation_id` | Leave it unset: with `mode="dev"`, startup fails |
| `doc` | One mapping with these keys; it replaces the other documentation options |



A `doc` mapping can also hold `parameters`, which win over `Args:` entries.

## Read the errors

The first rows stop the application at construction.



| You see | Why | Do this |
| --- | --- | --- |
| `FIELD_PARAM_TYPE_MISMATCH: User.post parameter 'name' asserts 'int', ...` | Annotation differs from the field | Remove it or use the field type |
| ``User.post must declare `self` as its first parameter.`` | No `self` | Add `self` |
| `Args: documents 'nope', which is not a handler argument.` | Unknown, repeated, or malformed `Args:` entry | Fix the entry |
| `Duplicate route transport: GET /users/x` | Two methods own one route | Change one route |
| `User.get is a reserved route name; ...` | `@job`, `@watch`, or `@network` on a verb name | Rename the method |
| `@STREAM requires GET or POST.` | Other verb | Use `@GET` or `@POST` |
| `idempotency is supported only on mutation endpoints` | `idempotency` on `GET` | Remove it |
| `AccessError: Route ... needs permission 'x', ...` | `access` does not declare the name | Declare it |
| 403 `permission_denied` `Authentication required` | The route requires a caller | Sign in, or set `auth=False` |
| 404 `not_found` | The method raised `NotFoundError` | Check the id |
| 422 | A value has the wrong type | Send the declared type |



Next: build an application step by step in
[Build your first application: the task tracker](../02-tutorial/01-first-app.md), or declare fields in
[Models and Fields](01-models-and-fields.md).
