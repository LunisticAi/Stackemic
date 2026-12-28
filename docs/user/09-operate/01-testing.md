# Test an application

Test your application without a server: call it as a user does, then check the saved data.

## Run a first test

Install the HTTP adapter, pytest, and `httpx2`, which the test client needs:

```bash
uv init --python 3.12
uv add 'stackemic[starlette]'
uv add --dev pytest httpx2
mkdir -p tests
```

Save the file below as `tests/test_users.py`. Next to `pyproject.toml`, run:

```bash
uv run python -m pytest -q tests/test_users.py
```

```text
..                                                                       [100%]
2 passed in 1.19s
```

```python title="tests/test_users.py"
from pathlib import Path

from sqlalchemy.orm import Session as OrmSession

from stackemic import GET, POST, STREAM, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Mapped, String, mapped_column
from stackemic.tooling.testing import StackemicTestClient, stream_sse
from stackemic.tooling.testing.helpers import LifespanTestClient
from stackemic.tooling.testing.seed import Seed

OPEN = {"auth": {"enabled": False, "required": False}}

class Notifications:
    def send(self, email: str) -> None:
        pass  # test double: sends nothing

class FailingNotifications:
    def send(self, email: str) -> None:
        raise RuntimeError("notification unavailable")

class User(Stack(BaseModel)):
    __tablename__ = "users"

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)

    def post(self, name, email):
        row = User(name=name, email=email)
        Session.add(row)
        return row

    def get(self):
        return Session.query(User).order_by(User.id).all()

    @POST
    def register(self, name, email):
        row = User(name=name, email=email)
        Session.add(row)
        self.ctx.notifications.send(email)
        return row

    @STREAM
    @GET
    def names(self):
        for row in Session.query(User).order_by(User.id):
            yield {"name": row.name}

def build_api(root: Path) -> Stackemic:
    return Stackemic(
        "test-users",
        stacks=[User],
        database=SQLite(root / "users.db"),
        prefix="/api",
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=root,
        ctx={"notifications": Notifications()},
        policy_defaults=OPEN,
    )

def test_create_user(tmp_path: Path) -> None:
    api = build_api(tmp_path)

    with LifespanTestClient(api.app) as client:
        created = client.post("/api/users", json={"name": "Ada", "email": "ada@example.com"})
        assert created.status_code == 201
        assert created.json()["email"] == "ada@example.com"

        invalid = client.post("/api/users", json={"email": "no-name@example.com"})
        assert invalid.status_code == 422

        assert len(api.stack(User).get()) == 1  # the database has one row

def test_failed_notification_rolls_back() -> None:
    with StackemicTestClient(
        stacks=[User],
        prefix="/api",
        ctx={"notifications": FailingNotifications()},
        policy_defaults=OPEN,
    ) as client:
        failed = client.post("/api/users/register", json={"name": "Ada", "email": "a@example.com"})
        assert failed.status_code == 500
        assert client.get("/api/users").json() == []  # no row was saved

        with OrmSession(client.stackemic.database_runtime.engine) as session:
            Seed(session).create(User, name="Grace", email="grace@example.com")

        lines = list(stream_sse(client, "GET", "/api/users/names"))
        assert lines == ['data: {"name": "Grace"}', ""]
```

Import your classes, not the application object of `app.py`: it uses your real database.

## Choose a test client



| You have | Use | It gives you |
| --- | --- | --- |
| An application object | `LifespanTestClient(api.app)` | Startup and shutdown around the `with` block |
| Stack classes | `StackemicTestClient(stacks=[...])` | A new application, temporary project and cache, database in memory |



`LifespanTestClient` comes from `stackemic.tooling.testing.helpers`. Both clients have
`get`, `post`, `put`, `patch`, `delete`, `options`, `head`, `request`, `stream`, and
`websocket_connect`. Use the last two in a `with` block. Outside a `with` block,
`LifespanTestClient` starts and stops the application for each request.



| `StackemicTestClient` argument | Default | Effect |
| --- | --- | --- |
| `stacks` | required | The Stack classes to serve |
| `name` | `"stackemic-test"` | Sets `client.name` only |
| `database` | in memory | Without `project_root`, a file database gets a first revision |
| `prefix` | `""` | Route prefix |
| `project_key` | random `test-...` | Application name |
| `project_root`, `cache_dir` | temporary | Project and cache folders |
| `mode` | `"prod"` | Runtime mode. `prod` refuses a bootstrap start |
| `adapters`, `runtime_tools`, other keywords | `Stackemic` defaults | Passed to `Stackemic`, for example `ctx` |



The block also has `client.stackemic`, `client.app`, and `client.runtime_root`. Routes are
closed in every mode until you open them.

## Choose the test database



| Test database | Where its tables come from |
| --- | --- |
| `SQLite(...)` file, bootstrap or dev | Committed revisions, else the models |
| `SQLite(...)` file, verify start | Revisions; `write_initial_revision(api)` writes the first one |
| `SQLite()` in memory | Revisions of the project, else the models |
| `testing_database_for(stacks)` | The given and referenced models, never revisions |



`write_initial_revision` also writes `alembic.ini` when the project has none. To change a
schema and keep data, see [Migrations and Recovery](04-migrations-and-recovery.md).

## Use the other helpers

From `stackemic.tooling.testing`:



| Helper | Use |
| --- | --- |
| `testing_database_for(stacks)` | An `SQLite` database in memory with the tables |
| `write_initial_revision(app, message="initial schema")` | Writes the first revision before startup. Returns its path |
| `stream_sse(client, method, url, params=None, timeout=None)` | Yields stream lines. Raises on an HTTP error status |
| `assert_sse_contains(lines, ["error"])` | Checks `event:` names. A late failure sends `event: error`; items have only `data:` |
| `unique_instance_name(prefix="test")` | A name such as `shop-53890f95` |
| `isolated_application_runtime(root=None)` | A `with` block for upgrade tests: your real installed runtime stays untouched |



## Seed test data

`stackemic.tooling.testing.seed` writes rows through an SQLAlchemy session.



| Call | Effect |
| --- | --- |
| `Seed(session, config=SeedConfig(auto_commit=True, random_seed=None))` | A seeder. `SeedConfig.id_prefix` has no effect |
| `.create(Model, commit=None, **values)` | Adds one row |
| `.create_many(Model, count, name="User {i}")` | Adds rows; `{i}` starts at 0 |
| `@seeder.factory(Model)` on `fn(i) -> dict` | `fn(count=3)` adds rows |
| `.cleanup(rollback=True)` | Rolls back. Committed rows stay; `rollback=False` deletes them |
| `seeded_context(session, auto_commit=True, cleanup_on_exit=True)` | A `with` block that ends with `.cleanup()`, so committed rows stay |
| `@seed(session, auto_commit=True)` | Passes a seeder to your function |
| `Seed.random_string(10, prefix="")`, `.random_email(domain="test.example.com")`, `.random_int(0, 1000)`, `.random_uuid()` | Random values that `.create` fills in |
| `Seed.sequence(start=1, prefix="")` | Numbered strings, with `next()` |



`.create` raises `SeedError` for a row that it cannot add. A failed final commit in
`.create_many` raises the SQLAlchemy error.

## Fix a failing test



| You see | Why | Do this |
| --- | --- | --- |
| `requires the httpx2 package` | `httpx2` is missing | `uv add --dev httpx2` |
| `403`, `Authentication required` | The route is closed | Set `policy_defaults`, or sign in |
| `Managed execution is unavailable outside the Stackemic ASGI lifespan.` | `api.stack(...)` outside a client block | Call it inside `with` |
| `Concurrent StackemicTestClient contexts are unsupported` | Two open clients | Close the first one |
| `An isolated application runtime is already active in this process.` | Nested isolation | Use one block |
| `already holds revisions` | `write_initial_revision` found revisions | Do not call it |



## Next steps

Test MCP on both protocols: [FastMCP](../08-adapters/03-fastmcp.md). Call a tool function
directly: [Transport context and endpoint errors](../04-basics/05-transport-context-and-errors.md). Test allowed and denied
requests: [Security](02-security.md).
