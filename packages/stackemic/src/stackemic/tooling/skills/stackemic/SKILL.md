---
name: stackemic
description: Build an ordinary Stackemic application, then choose a focused task guide for its next capability.
---

<!-- docsdoc:managed-skill -->

<!-- docsdoc:skill-dependencies {"references":["stackemic-app-architecture","stackemic-cli","stackemic-composition","stackemic-dynamic-stacks","stackemic-embeddings","stackemic-extension-authoring","stackemic-integrations","stackemic-mcp","stackemic-production","stackemic-schema-lifecycle","stackemic-vectors"],"skill":"stackemic","version":1} -->

# Stackemic

## Overview

| Name | Meaning | In the application below |
| --- | --- | --- |
| Model | One kind of saved record and its fields | `name`, `email` |
| Stack | A model and its operations | `class User(Stack(BaseModel))` |
| Endpoint | An operation that a caller invokes | `post`, `get` under `/api/users` |
| `self` | The request context, never the saved row | `self.ctx` |

`Session` is the database work of the current request: query, add, commit, roll
back. Exact rules: [Models and fields](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/01-models-and-fields.md),
[Endpoints](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/02-endpoints.md),
[Session and database](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/03-session-and-database.md).

### Your first result

One tutorial grows one project-tracker application. It resets the database once,
in chapter 4.

| Page | You get |
| --- | --- |
| [Install Stackemic](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/01-start/01-install.md) | the `stackemic` initializer, `uv`, the project layout |
| [Build your first application: the task tracker](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/01-first-app.md) | one SQLite `Task` application, called over HTTP |
| [Build the tracker frontend](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/02-frontend.md) | a typed browser interface |
| [Design operator and audit CLIs](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/03-cli.md) | terminal commands |
| [Design support and admin MCP personas](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/04-mcp.md) | agent tools |
| [Group tasks into projects](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/05-project-task-hybrid.md) | projects |
| [Attach comments with a Constellation](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/06-task-comments.md) | comments |
| [Share one report formatter](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/07-shared-report-service.md) | a shared report |
| [Give reporting its own Orbit](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/08-reporting-orbit.md) | a reporting Orbit |
| [Contribute behavior with a plugin](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/09-plugins.md) | a plugin |

## Workflow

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

## Checks

Before you add an advanced capability, check:

- one database and one route graph;
- field, method, `self` context, and client names agree in Python and HTTP;
- one successful request;
- one validation failure;
- one assertion that reads the saved row.

## Examples

In `User`, this `register` returns the saved row, read back through `get`:

```python
@POST
def register(self, name, email, display_name):
    user = User.post(self, name=name, email=email, display_name=display_name)
    return User.get(self, email=user.email)
```

## Body

Use [Build your first application: the task tracker](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/02-tutorial/01-first-app.md) for ordinary create, read,
update, and delete. Otherwise choose by task:

| Task | Read | Skill |
| --- | --- | --- |
| Combine features in one application | [Hybrid Stacks](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/05-composition/03-hybrid-stacks.md) | [stackemic-composition](../stackemic-composition/SKILL.md) |
| Decide who owns data, tenancy, transactions, providers | [Advanced App Architecture](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/05-composition/09-app-architecture.md) | [stackemic-app-architecture](../stackemic-app-architecture/SKILL.md) |
| Create many resources from configuration | [Factories and Artefacts](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/05-composition/05-factories.md) | [stackemic-dynamic-stacks](../stackemic-dynamic-stacks/SKILL.md) |
| Find documents by meaning, not keywords | [Add vector retrieval](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/04-vectors.md) | [stackemic-vectors](../stackemic-vectors/SKILL.md) |
| Turn text into vectors | [Embed text](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/18-embeddings.md) | [stackemic-embeddings](../stackemic-embeddings/SKILL.md) |
| Serve HTTP, frontend, CLI, MCP from one graph | [Publish endpoints through adapters](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/03-guides/02-publish-endpoints.md) | [stackemic-integrations](../stackemic-integrations/SKILL.md) |
| Customize terminal commands | [Typer](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/08-adapters/04-typer.md) | [stackemic-cli](../stackemic-cli/SKILL.md) |
| Expose agent tools, resources, prompts | [FastMCP](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/08-adapters/03-fastmcp.md) | [stackemic-mcp](../stackemic-mcp/SKILL.md) |
| Write a plugin or adapter | [Author extensions](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/developer/02-extensions/01-author-extensions.md) | [stackemic-extension-authoring](../stackemic-extension-authoring/SKILL.md) |
| Change stored structure (Alembic is the only schema writer) | [Schema Lifecycle](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/09-operate/05-schema-lifecycle.md) | [stackemic-schema-lifecycle](../stackemic-schema-lifecycle/SKILL.md) |
| Serve real users | [Production](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/09-operate/03-production.md) | [stackemic-production](../stackemic-production/SKILL.md) |

### Find a capability

- Stack — [Stack](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/00-stacks.md)
- Models and fields — [Models and fields](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/01-models-and-fields.md)
- Relationships — connect records: [Models and fields](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/01-models-and-fields.md)
- Validation and returns — [Request contracts](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/04-request-contracts.md)
- Endpoints, root verbs, and decorators — [Endpoints](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/02-endpoints.md)
- Queries — filter, order, paginate: [Query helpers](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/06-query-helpers.md)
- Collections — [Collection Endpoints](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/02-collection-endpoints.md)
- Session and transactions — [Session and database](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/03-session-and-database.md)
- SQL database choice — SQLite: [SQLite options](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/10-reference/05-sqlite-options.md)
- Services and capabilities — [Endpoint context](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/04-basics/07-endpoint-context.md)
- Static composition — [Hybrid Stacks](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/05-composition/03-hybrid-stacks.md)
- Constellations — companion data: [Constellations](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/05-composition/04-constellations.md)
- Orbits — group of Stacks and plugins: [Orbits](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/05-composition/05-orbits.md)
- Child applications — [Application Composition](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/05-composition/06-application-composition.md)
- Plugins — [Plugins](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/00-plugins.md)
- Adapters — [Adapters](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/01-adapters.md)
- Python and TypeScript clients — [Python Client](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/12-python-client.md), [Generated JavaScript and TypeScript clients](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/10-generated-clients.md)
- MCP, CLI, and WebMCP — [FastMCP](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/08-adapters/03-fastmcp.md), [Typer](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/08-adapters/04-typer.md), [WebMCP](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/08-adapters/06-webmcp.md)
- Streaming and WebSockets — [Streaming and WebSockets](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/09-streaming-and-websockets.md)
- Live feed — push changes to browsers: [Streaming and WebSockets](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/09-streaming-and-websockets.md)
- File uploads — [File Uploads](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/03-file-uploads.md)
- Generated and stored files — `self.files`: [Files](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/16-files.md)
- Factories and Artefacts — [Factories and Artefacts](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/05-composition/05-factories.md)
- Vectors — [Add vector retrieval](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/04-vectors.md)
- Embeddings — [Embed text](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/18-embeddings.md)
- Durable jobs, scheduled jobs, and watchers — [Durable Jobs](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/05-durable-jobs.md), [Route Watcher](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/14-route-watcher.md)
- Node network — [Node Network](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/15-node-network.md)
- Network tasks and leases — [Network tasks and leases](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/17-network-tasks-and-leases.md)
- Security — authentication and policy: [Auth And Security](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/09-operate/02-security.md)
- Rate limiting — [Rate Limiting](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/07-rate-limiting.md)
- Route resilience — [Route Resilience](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/08-route-resilience.md)
- Idempotency — safe retries: [Idempotency](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/07-plugins/05-idempotency.md)
- Caching — [Cache](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/07-plugins/03-caching.md)
- Push — [Push](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/07-plugins/13-push.md)
- Testing — [Test an application](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/09-operate/01-testing.md)
- Schema lifecycle — [Schema Lifecycle](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/09-operate/05-schema-lifecycle.md)
- Production — [Production](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/09-operate/03-production.md)
- DevTools and editor tooling — [Use developer tools](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/13-developer-tools.md), [Read editor diagnostics](https://github.com/Lunisticai/Stackemic/blob/v0.3.1/docs/user/06-capabilities/14-editor-diagnostics.md)
