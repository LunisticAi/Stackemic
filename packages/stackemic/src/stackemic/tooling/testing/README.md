# `stackemic.tooling.testing`

Testing utilities for isolated Stackemic runtime behavior.

## Exposed helpers (`__init__.py`)
- `StackemicTestClient(...)`
- `testing_database_for(...)`
- `write_initial_revision(app)`
- `stream_sse(...)`
- `assert_sse_contains(...)`
- `unique_instance_name(...)`

## Additional testing modules
- `seed.py`
  - `Seed`, `SeedConfig`, `SeedError`
  - fluent test data creation (`create`, `create_many`, factories, seeded context)

## Practical usage
- Runtime tests: `StackemicTestClient`.
- In-memory database fixture: `testing_database_for` builds the tables through Alembic operations of the models.
- File database fixture: `write_initial_revision(app)` writes `alembic.ini` and `migrations/` when the project has none, then writes the first revision of the app into `<project_root>/migrations/versions`. It raises `RuntimeError` when the folder already holds revisions. Tests run Alembic in-process, so the spec `app:app` in the written `env.py` is used only by a manual `alembic` run. Tests with a file database in bootstrap or dev mode need no revision. Use `write_initial_revision(app)` in tests of verify startup or migrations.
- Deterministic fixture generation: `Seed` with fixed random seed.

## Isolated runtime client

`StackemicTestClient` is the canonical way to exercise Stackemic HTTP behavior in tests:

```python
from stackemic import BaseModel, GET, Stack
from stackemic.tooling.testing import StackemicTestClient


class Item(Stack(BaseModel)):
    __tablename__ = "items"
    name: str

    @GET
    def list_items(self):
        return [{"name": "test"}]


with StackemicTestClient("shop", stacks=[Item], prefix="/api") as client:
    response = client.get("/api/items")
```

Each client context creates a unique `project_key`, temporary project root,
temporary `STACKEMIC_CACHE_DIR`, and an in-memory SQLite database by default.
Adapters that expose `isolate_for_testing(service_home=...)` receive a
temporary service directory so tests do not reuse dev or prod service records.

## Installed-application runtime isolation

`isolated_application_runtime(root=None)` sets `STACKEMIC_ISOLATED_RUNTIME_ROOT`
for the context. Every installed-application runtime home, lifecycle lock,
startup fence, maintenance lease, and service record then resolves under that
private root, so a test can use the real application name, for example with
`upgrade_candidate_application()`, without observing, locking, or stopping the
installed runtime of the same application. Runtimes that the test starts
inherit the root and are stopped when the context exits. Supervisor
registration is refused. Without `root`, a temporary root is created and
removed. Only one isolation context can be active in a process.
