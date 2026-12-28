# `Stackemic(...)` constructor reference

`Stackemic(project_key, **options)` turns your Stacks into an ASGI application on
`.app`.

```python title="app.py"
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite

class Item(Stack(BaseModel)):
    __tablename__ = "items"
    name: str

    @GET(auth=False)  # public
    def list(self):
        return [item.name for item in Session.query(Item).all()]

    @POST(auth=False)
    def create(self, name: str):
        Session.add(Item(name=name))
        return {"created": name}

    @GET  # closed by default
    def count(self):
        return Session.query(Item).count()

api = Stackemic(
    "shop",  # the project_key
    stacks=[Item],
    database=SQLite(":memory:"),
    prefix="/api",
    mode="dev",
)
app = api.app
```

```python title="call.py"
from app import Item, api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    print(client.post("/api/items/create", json={"name": "ink"}).json())  # write
    print(client.get("/api/items/list").json())  # read
    print(client.get("/api/items/count").status_code)  # closed route
    print(api.stack(Item, principal="ada").count())  # same process, no HTTP
```

```text title="Output of python call.py (stdout)"
{'created': 'ink'}
['ink']
403
1
```

Required: `project_key`, `database`, and one of `stacks`, `factories`, `orbits`, or `apps`.
All arguments after `project_key` are keyword-only.

## Pass a class or an object

`orbits`, `plugins`, `disabled_plugins`, `adapters`, and `database` take an object, or a class when you need no options:

```python
Stackemic("shop", stacks=[Item], orbits=[Git], plugins=[Timestamps], database=SQLite)
Stackemic("shop", stacks=[Item], orbits=[Git(endpoints=True)], database=SQLite("shop.db"))
```

`database=SQLite` is an in-memory database, as `SQLite()` is: its data is lost when the application stops. A class that needs an option is refused, and the error names it:

```text
plugins=: Region needs code. Write Region(code=...).
```

`Stack(..., plugins=[Timestamps])` and `Orbit(..., plugins=[Timestamps])` follow the same rule.

## Use the application object



| Member | What it gives you |
| --- | --- |
| `.app` | The ASGI application. `api` itself is ASGI-callable too. |
| `.routes`, `.config` | The route objects and the merged route graph. |
| `.database_url` | The resolved database URL. |
| `.stack(Item, principal=None)` | Calls endpoints in the same process. Without a `principal`, a closed route raises `PermissionDeniedError`. |
| `.astack(Item, principal=None)` | The same, with `await`. |
| `.apply_seeds(profile="default", session_factory=None)` | Inserts the `seeds` rows. |
| `.on_start`, `.on_stop` | Decorators for lifecycle hooks. See [Runtime Bootstrap](../09-operate/06-bootstrap.md). |
| `.add_middleware(cls, **options)` | Adds ASGI middleware after construction. |
| `.set_router(other_app)` | Mounts the routes and lifespan on a Starlette or FastAPI application. |
| `.sync()` | Writes artifacts and generated clients to the cache; returns their paths. |
| Adapter exports | Client facades: [Adapter output contracts](14-adapter-outputs.md). |



## Seed data

`seeds` is `{Model: [row, ...]}`. `seed_on_startup=True` inserts the rows of the
`seed_profile` at startup, and `apply_seeds` inserts them on demand. A key must be a `BaseModel`
class, so a seeded model has its own class, apart from its `Stack`.

```python title="seeds.py"
from stackemic import GET, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient

class Unit(BaseModel):  # the seed key
    __tablename__ = "units"
    name: str

class Units(Stack(Unit)):
    @GET(auth=False)
    def list(self):
        return [unit.name for unit in Session.query(Unit).all()]

api = Stackemic(
    "shop",
    stacks=[Units],
    database=SQLite(":memory:"),
    seeds={Unit: [{"name": "box"}]},
    seed_on_startup=True,
    mode="dev",
)

with LifespanTestClient(api.app):
    print(api.stack(Units).list())  # inserted at startup
    api.apply_seeds(profile="demo")  # not the seed_profile: does nothing
    print(api.stack(Units).list())
    api.apply_seeds()  # profile="default": inserts the rows again
    print(api.stack(Units).list())
```

```text title="Output of python seeds.py (stdout)"
['box']
['box']
['box', 'box']
```

Rows are committed per model, never updated. A second run adds them again, or raises
`RuntimeError` on a unique key. Seeds are not a migration.

## Add hooks and CORS

```python title="hooks.py"
from app import Item
from stackemic import Stackemic
from stackemic.databases import SQLite
from stackemic.errors import ValidationError
from stackemic.tooling.testing.helpers import LifespanTestClient

def check_name(spec, payload, request, config):
    if payload.get("name") == "":
        raise ValidationError("name is empty")

stages = []

def trace(stage, spec, value):  # stage: "pre", "post", or "error"
    stages.append(f"{stage} {spec.method_name}")

api = Stackemic(
    "shop",
    stacks=[Item],
    database=SQLite(":memory:"),
    prefix="/api",
    validation_policy=check_name,
    events_policy=trace,
    cors={"allow_origins": ["https://app.example.com"]},
    mode="dev",
)

with LifespanTestClient(api.app) as client:
    for name in ["ink", ""]:
        r = client.post("/api/items/create", json={"name": name})
        print(r.status_code, r.json().get("detail", {}).get("message") or r.json())
    r = client.get("/api/items/list", headers={"Origin": "https://app.example.com"})
    print(r.headers["access-control-allow-origin"])
    print(stages)
```

```text title="Output of python hooks.py (stdout)"
201 {'created': 'ink'}
422 name is empty
https://app.example.com
['pre create', 'post create', 'error create', 'pre list', 'post list']
```

Hooks can be `async def`, except `error_mapper`. See
[Policies](../06-capabilities/06-request-policies.md).



| Option | Signature | Effect |
| --- | --- | --- |
| `auth_policy` | `(spec, request, config)` | Runs on closed routes; raise to refuse. With an `Auth` plugin it only adds restrictions; without one it is the only authority. |
| `rate_limit_policy` | `(spec, request, config) -> headers or None` | Runs on routes with a rate limit. Raise `RateLimitError` for 429. |
| `validation_policy` | `(spec, payload, request, config)` | Raise `ValidationError` for 422. |
| `events_policy` | `(stage, spec, value)` | A failure in `pre` or `post` answers 500. |
| `policy_plugins` | List of `PolicyPlugin` | Hooks `before`, `after`, `on_error`, `finalize`, each `(context, config)`. Runs only on routes with a policy of its `name`, such as `policy_defaults={"tag": True}`. `identity=True` runs before input validation. See [Plugin contracts](16-plugin-contracts.md). |
| `error_mappings` | `{ExceptionClass: {"status": 409} }` | Fixed HTTP status. The most specific class wins. See [Error Mapping](08-error-mapping.md). |
| `error_mapper` | `(exception, spec) -> StackemicError or None` | Translates other exceptions. |



With CORS on, responses send `Cross-Origin-Resource-Policy: cross-origin`.
See [Security](../09-operate/02-security.md).



| `cors` key | Default | Rule |
| --- | --- | --- |
| `allow_origins` | Required | Non-empty list. `"*"` is refused. |
| `allow_credentials` | `False` | Lets browsers send credentials. |
| `allow_methods` | `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS` | List of methods. |
| `allow_headers` | `Authorization`, `Content-Type`, `X-Request-ID`, `X-API-Key`, `Idempotency-Key`, `Last-Event-ID`, and the `Mcp-` headers of MCP clients | List of request headers. Replaces the default. |
| `expose_headers` | `Content-Disposition`, `ETag`, `Location`, `Mcp-Session-Id`, `Retry-After`, `WWW-Authenticate`, `X-Request-ID` | List of response headers that a page can read. Replaces the default. |



## Composition options



| Option | Default | Effect |
| --- | --- | --- |
| `stacks` | `None` | Stack classes to register. |
| `factories` | `None` | Factory classes, expanded at construction. See [Factories and Artefacts](../05-composition/05-factories.md). |
| `orbits` | `None` | Static composition units. See [Orbits](../05-composition/05-orbits.md). |
| `apps` | `None` | Complete `Stackemic` applications to compose. See [Application Composition](../05-composition/06-application-composition.md). |
| `apps_modes` | `None` | Required with `apps`: child name to `"merge"` or `"preserve"`. |
| `apps_prefixes` | `None` | Merged child name to a prefix such as `"Billing"` for schema names, client exports, and default route, MCP, and CLI names. |
| `base_model` | `stackemic.BaseModel` | Base class of every persisted model. See [Models and Fields](../04-basics/01-models-and-fields.md). |
| `ctx` | `None` | Mapping, or callable that returns one. Endpoints read `self.ctx.<name>`. |
| `plugins` | `None` | Plugins. One with the name of a default plugin replaces it, such as `SecureHeaders({...})`. |
| `disabled_plugins` | `None` | Plugins to turn off, such as `SecureHeaders()`. |
| `middlewares` | `None` | List of `(middleware_class, options_dict)` tuples. |
| `interfaces` | `None` | `InterfaceSurfaceDeclaration` values, for adapter authors. See the developer page "Author extensions". |



## Storage and background options



| Option | Default | Effect |
| --- | --- | --- |
| `database` | Required | A SQLite database, such as `SQLite("app.db")`. See [Session and Database](../04-basics/03-session-and-database.md). |
| `schema_management` | By `mode` | `SchemaManagementConfig` or mapping: bootstrap or verify at startup. See [Schema Management Reference](11-schema-management.md). |
| `vectors` | `None` | `LanceDB(...)` or `SQLiteVectors(...)`. See [Add vector retrieval](../06-capabilities/04-vectors.md). |
| `embeddings` | `None` | Mapping of name to provider from `stackemic.embeddings`; works without `vectors`. See [Embed text](../06-capabilities/18-embeddings.md). |
| `embedding_cache` | `MemoryEmbeddingCache(10_000)` | `SQLiteEmbeddingCache(path)` keeps vectors across restarts. `MemoryEmbeddingCache(0)` disables caching. |
| `jobs` | `None` | `JobsConfig` or mapping. Runs `@job` methods after commit; needs file-backed SQLite. Finished jobs are deleted after 7 days (`finished_retention_seconds`). See [Durable Jobs](../06-capabilities/05-durable-jobs.md). |
| `network` | `None` | `Network(...)`, a peer-to-peer node network. Needs file-backed SQLite and `stackemic-core[network]`. See [Node Network](../06-capabilities/15-node-network.md). |
| `network_contribution` | `None` | `NetworkContribution(...)`: declarations added to your `network=`, or to the root that merges this application. |
| `files` | `None` | `Files(...)` file locations. See [Files](../06-capabilities/16-files.md). |



## Routing and request options



| Option | Default | Effect |
| --- | --- | --- |
| `prefix` | `""` | Path before every route, such as `"/api"`. |
| `public_origin` | `None` | The one origin that remote clients use, `https://host[:port]`. `http` is for loopback hosts only. Another host gets `421`. |
| `allowed_hosts` | `()` | More accepted host names, with `*` patterns. `["*"]` turns the host rule of HTTP routes off. |
| `adapters` | `None` | `None` gives the default ASGI adapter. Non-ASGI adapters add outputs; one ASGI adapter replaces the default. See [Adapter output contracts](14-adapter-outputs.md). |
| `cors` | `False` | `False`, `None`, or the dictionary above. |
| `access` | `None` | `stackemic.access.Access`: permissions and roles. Without it, the only permission is `admin`. See [Policies](../06-capabilities/06-request-policies.md). |
| `policy_defaults` | `None` | Policies for all routes. Its `auth`, `validation`, and `rate_limit` entries also restrict merged children. |
| `request_logging` | `True` | `False` turns access logs off; request IDs stay. A dict sets `log_request_start` and `excluded_paths`. |
| `max_body_bytes` | `1048576` | Request body limit, JSON and multipart. A route can override it. |
| `debug_errors` | `None` | `True` returns tracebacks. `None`: on in dev, off in prod. |



## Runtime and project options



| Option | Default | Effect |
| --- | --- | --- |
| `project_key` | Required | The only application identifier: logs, caches, migrations, and the Vite plugin `projectKey`. |
| `project_root` | [Found from your code](#how-the-project-root-is-found) | Project folder. Relative SQLite paths anchor to it. To verify a file database in production, set an absolute path without symlinks. |
| `migrations` | `<project_root>/migrations` | Folder with `versions/`; relative to `project_root`. A merged child that sets it keeps its own revisions. |
| `runtime_origin` | `None` | Loopback origin of a server you start yourself, such as `http://127.0.0.1:8000`, for development discovery and Swagger. |
| `mode` | `"auto"` | `"auto"`, `"dev"`, `"prod"`. `auto` gives `prod` unless `STACKEMIC_MODE`, `STACKEMIC_ENV`, `APP_ENV`, or `ENV` says `dev`; CI forces `prod`. |
| `runtime_tools` | By `mode` | `"auto"`, `"dev"`, `"prod"`, or `{"dev": {...}, "prod": {...}}` with `health`, `devtools`, `loopback`, `tokens`. See [Runtime Tools and DevTools](../09-operate/09-runtime-tools.md). |
| `startup_report` | `"auto"` | `"auto"` reports on stderr when a served application is ready. `"off"` is silent. |
| `request_timeout_seconds` | `30.0` | Limit for a non-streaming request, a private method call, or a stream until its response starts. A `resilience.timeout_seconds` replaces it, also with a longer value. |
| `readiness_timeout_seconds` | `0.25` | Limit for readiness checks. |
| `shutdown_timeout_seconds` | `5.0` | Time open requests, WebSockets, and workers get to end; also shared by all `on_stop` hooks. |
| `sync_worker_limit` | `64` | Concurrent synchronous workers. |
| `seeds`, `seed_on_startup`, `seed_profile` | `None`, `False`, `"default"` | See above. |



### How the project root is found

Without `project_root`, Stackemic looks for the closest folder with a `pyproject.toml`, `package.json`, or `.git`. The first match wins:

```mermaid
flowchart LR
    A["At or above the file that calls Stackemic(...)"] -->|none| B["At or above the files of the stacks"]
    B -->|none| C["At or above the current directory"]
    C -->|none| D["The current directory"]
```

The program that starts the application, such as Uvicorn, does not change the result. Print `api.project_root` to see it. Set `project_root` when the application has no project file and starts from different folders.

A SQLite lock wait that is not shorter than `request_timeout_seconds` warns at construction with
`SQLiteBusyTimeoutWarning`: [SQLite Options](05-sqlite-options.md).

## Fix a construction error



| You see | Why | Do this |
| --- | --- | --- |
| `TypeError: ... accepts Stack classes` | A model in `stacks` | Pass `Stack(Model)` or a subclass of it |
| `TypeError: ... unexpected keyword argument` | Unknown option | Check the tables above |
| `TypeError` that names `auth` | Not a constructor option | `Auth(...)` from `stackemic.plugins.auth`, in `plugins=[...]` |
| `TypeError` that names `telemetry` | Not a constructor option | `Telemetry(...)`, in `plugins=[...]` |
| `TypeError` that names `model_plugins` | Not a constructor option | `plugins=[...]`, or `Stack(..., Plugin)` for one stack |
| `ValueError: CORS allow_origins must be a non-empty list` | Missing list or `"*"` | List each origin |
| `TypeError: cors must be False/None or a dict` | Such as `cors=True` | Pass the dictionary |
| `Seed model key must be a registered persisted model class.` | A `seeds` key is not a `BaseModel` class of a Stack | See "Seed data" |
| `ValueError: apps_modes must define exactly one mode` | A child has no mode | Name every child in `apps_modes` |
| `ValueError: Durable jobs require a file-backed SQLite database.` | `jobs=` with `:memory:` | Use `SQLite("app.db")` |
| `AccessError: ... needs permission` | Permission not declared | Declare it in `access=` |
| `AssertionError: Routed paths must start with '/'` | `prefix="api"` | Write `prefix="/api"` |



Next: [Build your first application: the task tracker](../02-tutorial/01-first-app.md), [Runtime Bootstrap](../09-operate/06-bootstrap.md).
