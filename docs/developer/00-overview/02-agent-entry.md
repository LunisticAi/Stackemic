# Application agent entry

This page is the source of the `stackemic` agent skill: core names, one complete
application, its checks, and where to go next. Building your first application?
Follow [Build your first application: the task tracker](../../user/02-tutorial/01-first-app.md).

## The four names in a Stackemic application

| Name | Meaning | In the application below |
| --- | --- | --- |
| Model | One kind of saved record and its fields | `name`, `email` |
| Stack | A model and its operations | `class User(Stack(BaseModel))` |
| Endpoint | An operation that a caller invokes | `post`, `get` under `/api/users` |
| `self` | The request context, never the saved row | `self.ctx` |

`Session` is the database work of the current request: query, add, commit, roll
back. Exact rules: [Models and Fields](../../user/04-basics/01-models-and-fields.md),
[Endpoints](../../user/04-basics/02-endpoints.md),
[Session and Database](../../user/04-basics/03-session-and-database.md).

## Your first result

One tutorial grows one project-tracker application. It resets the database once,
in chapter 4.

| Page | You get |
| --- | --- |
| [Install Stackemic](../../user/01-start/01-install.md) | the `stackemic` initializer, `uv`, the project layout |
| [Build your first application: the task tracker](../../user/02-tutorial/01-first-app.md) | one SQLite `Task` application, called over HTTP |
| [Build the tracker frontend](../../user/02-tutorial/02-frontend.md) | a typed browser interface |
| [Design operator and audit CLIs](../../user/02-tutorial/03-cli.md) | terminal commands |
| [Design support and admin MCP personas](../../user/02-tutorial/04-mcp.md) | agent tools |
| [Group tasks into projects](../../user/02-tutorial/05-project-task-hybrid.md) | projects |
| [Attach comments with a Constellation](../../user/02-tutorial/06-task-comments.md) | comments |
| [Share one report formatter](../../user/02-tutorial/07-shared-report-service.md) | a shared report |
| [Give reporting its own Orbit](../../user/02-tutorial/08-reporting-orbit.md) | a reporting Orbit |
| [Contribute behavior with a plugin](../../user/02-tutorial/09-plugins.md) | a plugin |

## Choose a specialist guide

Use [Build your first application: the task tracker](../../user/02-tutorial/01-first-app.md) for ordinary create, read,
update, and delete. Otherwise choose by task:

| Task | Read | Skill |
| --- | --- | --- |
| Combine features in one application | [Hybrid Stacks](../../user/05-composition/03-hybrid-stacks.md) | `stackemic-composition` |
| Decide who owns data, tenancy, transactions, providers | [Application Architecture](../../user/05-composition/09-app-architecture.md) | `stackemic-app-architecture` |
| Create many resources from configuration | [Factories and Artefacts](../../user/05-composition/05-factories.md) | `stackemic-dynamic-stacks` |
| Find documents by meaning, not keywords | [Add vector retrieval](../../user/06-capabilities/04-vectors.md) | `stackemic-vectors` |
| Turn text into vectors | [Embed text](../../user/06-capabilities/18-embeddings.md) | `stackemic-embeddings` |
| Serve HTTP, frontend, CLI, MCP from one graph | [Publish endpoints through adapters](../../user/03-guides/02-publish-endpoints.md) | `stackemic-integrations` |
| Customize terminal commands | [Typer](../../user/08-adapters/04-typer.md) | `stackemic-cli` |
| Expose agent tools, resources, prompts | [FastMCP](../../user/08-adapters/03-fastmcp.md) | `stackemic-mcp` |
| Write a plugin or adapter | [Author extensions](../02-extensions/01-author-extensions.md) | `stackemic-extension-authoring` |
| Change stored structure (Alembic is the only schema writer) | [Schema Lifecycle](../../user/09-operate/05-schema-lifecycle.md) | `stackemic-schema-lifecycle` |
| Serve real users | [Production](../../user/09-operate/03-production.md) | `stackemic-production` |

## Find a capability

- Stack — [Stack](../../user/04-basics/00-stacks.md)
- Models and fields — [Models and Fields](../../user/04-basics/01-models-and-fields.md)
- Relationships — connect records: [Models and Fields](../../user/04-basics/01-models-and-fields.md)
- Validation and returns — [Request Contracts](../../user/04-basics/04-request-contracts.md)
- Endpoints, root verbs, and decorators — [Endpoints](../../user/04-basics/02-endpoints.md)
- Queries — filter, order, paginate: [Query Helpers](../../user/04-basics/06-query-helpers.md)
- Collections — [Collection Endpoints](../../user/06-capabilities/02-collection-endpoints.md)
- Session and transactions — [Session and Database](../../user/04-basics/03-session-and-database.md)
- SQL database choice — SQLite: [SQLite Options](../../user/10-reference/05-sqlite-options.md)
- Services and capabilities — [Endpoint Context](../../user/04-basics/07-endpoint-context.md)
- Static composition — [Hybrid Stacks](../../user/05-composition/03-hybrid-stacks.md)
- Constellations — companion data: [Constellations](../../user/05-composition/04-constellations.md)
- Orbits — group of Stacks and plugins: [Orbits](../../user/05-composition/05-orbits.md)
- Child applications — [Application Composition](../../user/05-composition/06-application-composition.md)
- Plugins — [Plugins](../../user/06-capabilities/00-plugins.md)
- Adapters — [Adapters](../../user/06-capabilities/01-adapters.md)
- Python and TypeScript clients — [Python Client](../../user/06-capabilities/12-python-client.md), [Generated JavaScript and TypeScript clients](../../user/06-capabilities/10-generated-clients.md)
- MCP, CLI, and WebMCP — [FastMCP](../../user/08-adapters/03-fastmcp.md), [Typer](../../user/08-adapters/04-typer.md), [WebMCP](../../user/08-adapters/06-webmcp.md)
- Streaming and WebSockets — [Streaming and WebSockets](../../user/06-capabilities/09-streaming-and-websockets.md)
- Live feed — push changes to browsers: [Streaming and WebSockets](../../user/06-capabilities/09-streaming-and-websockets.md)
- File uploads — [File Uploads](../../user/06-capabilities/03-file-uploads.md)
- Generated and stored files — `self.files`: [Files](../../user/06-capabilities/16-files.md)
- Factories and Artefacts — [Factories and Artefacts](../../user/05-composition/05-factories.md)
- Vectors — [Add vector retrieval](../../user/06-capabilities/04-vectors.md)
- Embeddings — [Embed text](../../user/06-capabilities/18-embeddings.md)
- Durable jobs, scheduled jobs, and watchers — [Durable Jobs](../../user/06-capabilities/05-durable-jobs.md), [Route Watcher](../../user/06-capabilities/14-route-watcher.md)
- Node network — [Node Network](../../user/06-capabilities/15-node-network.md)
- Network tasks and leases — [Network tasks and leases](../../user/06-capabilities/17-network-tasks-and-leases.md)
- Security — authentication and policy: [Security](../../user/09-operate/02-security.md)
- Rate limiting — [Rate Limiting](../../user/06-capabilities/07-rate-limiting.md)
- Route resilience — [Route Resilience](../../user/06-capabilities/08-route-resilience.md)
- Idempotency — safe retries: [Idempotency](../../user/07-plugins/05-idempotency.md)
- Caching — [Cache](../../user/07-plugins/03-caching.md)
- Push — [Push](../../user/07-plugins/13-push.md)
- Testing — [Test an application](../../user/09-operate/01-testing.md)
- Schema lifecycle — [Schema Lifecycle](../../user/09-operate/05-schema-lifecycle.md)
- Production — [Production](../../user/09-operate/03-production.md)
- DevTools and editor tooling — [Use developer tools](../../user/06-capabilities/13-developer-tools.md), [Read editor diagnostics](../../user/06-capabilities/14-editor-diagnostics.md)

## Build the smallest application

One stack, one database, one `Stackemic` object. `api` is the runtime; `app` is
the ASGI application that an HTTP server runs. Save this as `app.py`:

```python
from pathlib import Path

from stackemic import BaseModel, POST, Session, Stack, Stackemic
from stackemic.errors import ValidationError
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column

class UserAlreadyExists(Exception):
    code = "user_already_exists"

    def __init__(self, email: str):
        self.message = "Email is already registered"
        self.details = {"email": email}
        super().__init__(self.message)

class NotificationService:
    def send_user_created(self, email: str) -> dict[str, str]:
        return {"channel": "memory", "email": email}

class User(Stack(BaseModel)):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)

    def post(self, name, email, display_name) -> "User":
        if not display_name.strip():
            raise ValidationError("display_name cannot be empty")
        if Session.query(User).filter(User.email == email).first() is not None:
            raise UserAlreadyExists(email)
        row = User(name=name, email=email, display_name=display_name)
        Session.add(row)
        Session.commit()
        return row

    def get(self, email=None) -> list["User"]:
        query = Session.query(User).order_by(User.id)
        if email:
            query = query.filter(User.email == email)
        return query.all()

    def patch(self, email, display_name: str | None = None) -> "User":
        row = Session.query(User).filter(User.email == email).one()
        if display_name is not None:
            if not display_name.strip():
                raise ValidationError("display_name cannot be empty")
            row.display_name = display_name
        Session.commit()
        return row

    @POST
    def register(self, name, email, display_name):
        user = User.post(self, name=name, email=email, display_name=display_name)
        receipt = self.ctx.notifications.send_user_created(user.email)
        return {"user": user, "notification": receipt}

def build_api(database_path: str | Path = "quickstart.db") -> Stackemic:
    return Stackemic(
        "quickstart",
        stacks=[User],
        database=SQLite(database_path),
        prefix="/api",
        mode="dev",
        ctx={"notifications": NotificationService()},
        error_mappings={UserAlreadyExists: {"status": 409}},
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )

api = build_api()
app = api.app
```

A parameter that matches a field takes its type and nullability from the field.
Omit the annotation, repeat the exact type, or write `T | None = None` when
`None` means the caller omitted it.

Import `Session` from `stackemic`, and pass `self` to a nested call. The root
operation owns commit and rollback:

```text
POST /api/users/register       one transaction
  ├─ User.post(self, ...)      stages the row, commit() waits
  └─ send_user_created(...)    runs before the SQL commit
success ─▶ commit        error ─▶ rollback, no row
```

So a notification can be sent for a row that is never committed. Use idempotency
for safe retries, and a durable outbox when delivery must follow the commit.

## See what it answers

Save this next to `app.py` and run `python call.py`. It prints the status of
each call, then the names that stayed in the database.

```python title="call.py"
from stackemic.tooling.testing.helpers import LifespanTestClient
from app import api, app

ada = {"name": "Ada", "email": "ada@example.com", "display_name": "Ada"}
bob = {"name": "Bob", "email": "bob@example.com", "display_name": "Bob"}

def fail(email):
    raise RuntimeError("notification unavailable")

with LifespanTestClient(app, raise_server_exceptions=False) as client:
    def register(body):
        response = client.post("/api/users/register", json=body)
        data = response.json() if response.status_code < 500 else {}
        print(response.status_code, data.get("notification") or data.get("detail", {}).get("code"))

    register(ada)
    register(ada)                             # same email
    register({**bob, "display_name": " "})    # blank name
    api.ctx["notifications"].send_user_created = fail
    register(bob)                             # fails after User.post
    print([user["name"] for user in client.get("/api/users").json()])
```

```text
201 {'channel': 'memory', 'email': 'ada@example.com'}
409 user_already_exists
422 validation_failed
500 None
['Ada']
```

The last call failed after `User.post`, so Bob was not saved.

## Call another operation in the same request

In `User`, this `register` returns the saved row, read back through `get`:

```python
@POST
def register(self, name, email, display_name):
    user = User.post(self, name=name, email=email, display_name=display_name)
    return User.get(self, email=user.email)
```

With this method, the same call for Ada on an empty database returns a list:

```python
users = client.post("/api/users/register", json=ada).json()
print([(user["id"], user["email"]) for user in users])
```

```text
[(1, 'ada@example.com')]
```

## Check the application

Before you add an advanced capability, check:

- one database and one route graph;
- field, method, `self` context, and client names agree in Python and HTTP;
- one successful request;
- one validation failure;
- one assertion that reads the saved row.
