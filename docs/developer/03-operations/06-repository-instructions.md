# Repository instructions

This page is for contributors who change the framework code, the examples, or the tests in this
repository. These rules keep examples, documentation and tests aligned. Docsdoc dispatch publishes
the agent guidance to the configured root files and adds its documentation policy automatically.

## Write an example that follows the rules

This application is the standard wiring: one stack, one adapter, three policy hooks and calls that
show the result.

```python title="app.py"
from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.errors import PermissionDeniedError, ValidationError
from stackemic.schema import Integer, Mapped, String, mapped_column

class User(Stack(BaseModel)):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(200))

    @POST
    def create(self, email):  # type from the field
        Session.add(User(email=email))
        Session.commit()
        return email

    @GET
    def list(self):
        return [user.email for user in Session.query(User)]

def permission(spec, request, config):
    if request.headers.get("x-role") != "admin":
        raise PermissionDeniedError("admin only")

def validation(spec, kwargs, request, config):
    if "@" not in kwargs.get("email", "@"):
        raise ValidationError("email needs an @")

def events(stage, spec, payload):
    print(stage, spec.http_method, spec.path)

api = Stackemic(
    "app",
    stacks=[User],
    database=SQLite("app.db"),
    adapters=[StarletteAdapter()],  # omit it for the installed default
    prefix="/api",
    auth_policy=permission,
    validation_policy=validation,
    events_policy=events,
    mode="dev",
    schema_management={"mode": "bootstrap"},
)
app = api.app
```

```python title="call.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import app

admin = {"x-role": "admin"}
with LifespanTestClient(app) as client:
    denied = client.get("/api/users/list")
    print(denied.status_code, denied.json()["detail"]["message"])

    client.post("/api/users/create", json={"email": "ada@example.com"}, headers=admin)
    bad = client.post("/api/users/create", json={"email": "ada"}, headers=admin)
    print(bad.status_code, bad.json()["detail"]["message"])
    print(client.get("/api/users/list", headers=admin).json())
```

`python call.py` prints these lines between its log lines. `events` prints the lines that start with
`pre`, `post` or `error`:

```text
error GET /api/users/list
403 admin only
pre POST /api/users/create
post POST /api/users/create
error POST /api/users/create
422 email needs an @
pre GET /api/users/list
post GET /api/users/list
['ada@example.com']
```

`spec` is the `RouteSpec` of the route. Stackemic has no built-in limiter: the fourth hook,
`rate_limit_policy`, enforces the `rate_limit=` option or the `__rate_limit__` class value. [Policies](../../user/06-capabilities/06-request-policies.md) owns the hook contract.

## Follow the endpoint rules



| Rule | Detail |
| --- | --- |
| Declare `self` first | It is the request context, not a model instance. Without it: `TypeError: ... must declare `self` as its first parameter` |
| Import `Session` from `stackemic` | Use `Session.add`, `query`, `commit` and `rollback` in the method body |
| Declare routes with decorators | `@GET`, `@POST`, `@PATCH`, `@PUT`, `@DELETE` |
| Set route options on the decorator | Options such as `cache_ttl` and `rate_limit` are part of the route configuration. Adapters route from `Stack.get_config().routes` |
| Call the declared method | `User.create(self, email=email)`. Stacks have no `bulk_create`, `batch_create` or `stream_create` |



[Endpoint Decorators and Autostart](../../user/10-reference/03-endpoint-decorators-and-autostart.md) lists the decorator options.

## Let the model type the parameters

A parameter with the name of a model field takes the type of that field. These are the results for
the field `title: Mapped[str]`:



| Parameter | Result |
| --- | --- |
| `title` | `str`. Prefer this form in examples |
| `title: str` | `str` |
| `title: str \| None = None` | The request can omit it or send null. The column definition stays the same |
| `title: str \| None` | `TypeError: FIELD_PARAM_TYPE_MISMATCH` |
| `title: int` | `TypeError: FIELD_PARAM_TYPE_MISMATCH` |
| `note: str` (not a field) | `str` |
| `note` (not a field) | `Any`: every value passes. Annotate it |



In a hybrid stack, only the fields of the stack subclass and of the primary model set types. A field
of another model does not override your annotation.

## Declare table metadata as class variables

Keep the field annotated and list its values in `__enums__`:

```python
# in User
__enums__ = {"status": ["draft", {"published": {"label": "Published"}}]}
status: Mapped[str] = mapped_column(String(20), default="draft")
```

```python
# after the class
print([model.enums for model in User.get_config().models.values()])
```

```text
[{'status': {'draft': {'label': 'Draft'}, 'published': {'label': 'Published'}}}]
```

This is metadata: a request with another `status` value is not rejected.

## Compose stacks



| You want | Use | Rule |
| --- | --- | --- |
| Tables and routes attached to a model | A `Constellation` | One class belongs to one primary. [Constellations](../../user/05-composition/04-constellations.md) |
| A workflow across several tables | `class Example(Stack(TableA, TableB)):` | Call the endpoints of the source tables. [Hybrid Stacks](../../user/05-composition/03-hybrid-stacks.md) |
| To register a `class User(Stack(BaseModel))` | `stacks=[User]` | Do not write `Stack(User)`. Stackemic accepts it and returns a class named `_StackBase` |



Name a companion table with a template when it depends on the primary. For the primary class `User`
with the table `users`:

| Template | Table |
| --- | --- |
| `{primary_table}_audit` | `users_audit` |
| `{main}_audit` or `{primary}_audit` | `user_audit` |
| `{primary_name}_audit` | `User_audit` |

## Keep the core independent of adapters

An adapter gets an `AdapterContext` from `Stackemic(...)` and builds routes through the shared
executor. Keep adapters thin and the core independent of storage.
[Author extensions](../02-extensions/01-author-extensions.md) shows how to write one.

## Put a test in the right folder

Unit tests live in `packages/stackemic/tests/unit`, and integration tests in
`packages/stackemic/tests/integration`. `make test-unit` skips integration tests, and
`make test-integration` runs them. The folder of a test sets its marker. The root `conftest.py` replaces any `integration`, `e2e` or
`benchmark` marker that you write.



| Folder in the path | Marker |
| --- | --- |
| `benchmarks` | `benchmark` |
| `e2e` | `e2e` |
| `integration` | `integration` |
| Any other | None: a unit test |



Each test gets a private runtime root in `STACKEMIC_ISOLATED_RUNTIME_ROOT`.



| Case | What to do or expect |
| --- | --- |
| A test leaves an application runtime running | The test fails at teardown |
| A killed pytest process leaves runtimes | The next session stops them |
| The tests of one module share a runtime | Use the `module_application_runtime_root` fixture |
| A test needs the account runtime root | Call `use_account_runtime_root(monkeypatch, home)` from `tools.test_runtime_isolation`. Never patch `_os_user_home` |



## Edit the documentation

Edit the templates under `.docsdoc/templates`. The files under `docs/` are generated. Keep the
rules on this page true in the code, the documentation, and the examples.
