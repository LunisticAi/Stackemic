# Runtime Bootstrap

One `Stackemic(...)` call with a `database=` object builds the application. The ASGI lifespan starts it and stops it. Register `on_start` and `on_stop` hooks to run your own code at those two moments.

```python title="app.py"
from stackemic import GET, BaseModel, RuntimeStartEvent, RuntimeStopEvent, Session, Stack, Stackemic
from stackemic.databases import SQLite

class User(Stack(BaseModel)):
    __tablename__ = "users"
    name: str

    @GET
    def count(self):
        return {"users": Session.query(User).count()}

database = SQLite("quickstart.db")
api = Stackemic(
    "my-project-key",
    stacks=[User],
    database=database,
    mode="dev",  # local only: builds the tables at startup
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app

@api.on_start
def started(event: RuntimeStartEvent) -> None:
    print("start:", event.reason, event.app_name)

@api.on_stop
def stopping(event: RuntimeStopEvent) -> None:
    print("stop:", event.reason)
```

```python title="run.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient  # runs the lifespan, needs httpx2

with LifespanTestClient(api.app) as client:
    print(client.get("/users/count").json())
    print(client.get("/_stackemic/ready").json()["code"])
```

`python run.py` prints this, without the log lines:

```text
start: direct my-project-key
{'users': 0}
ok
stop: shutdown
```

An ASGI server such as `uvicorn app:app` runs the same lifespan. Keep its lifespan support enabled.

## Know when the application takes requests

One lifespan, from top to bottom:

```text
Stackemic(...)         assembles routes and adapters       status: assembled
      │
lifespan starts                                            status: starting
      │   database, schema, seeds
      │   jobs, node network, plugins, router
      │   on_start hooks
      ▼
requests are served                                        status: ready
      │
lifespan stops
      │   on_stop hooks, then the services in reverse order
      ▼
database closed                                            status: assembled
```

`api.runtime_state.status` holds the status. A start that fails sets `failed` and keeps the exception in `api.runtime_state.startup_error`.



| You see | Why | Do this |
| --- | --- | --- |
| 503 `runtime_not_ready` | A call arrived before `ready` or after shutdown | Start through the lifespan, such as `LifespanTestClient` |
| 503 `runtime_startup_failed` | The start failed | Read `startup_error` |
| `Stackemic runtime lifespan is already active.` | A second lifespan opened on the same object | Run one lifespan at a time |
| `database is required. Pass database=SQLite("app.db").` | No `database=` | Pass one. SQLite is the supported backend. |
| `mode must be one of: auto, dev, prod` | Unknown `mode` | Use one of the three |
| `Unknown runtime environment value for ENV: qa` | `mode="auto"` read an unknown `STACKEMIC_MODE`, `STACKEMIC_ENV`, `APP_ENV`, or `ENV` | Set a known value, or pass `mode=` |



Configuration errors are raised by `Stackemic(...)`, before any route exists. You do not call `metadata.create_all(...)`.

## Run your code at start and stop

`api.on_start` and `api.on_stop` take an `async def` or a plain function, work as decorators, and return the function unchanged. This hook stops the start:

```python title="fail.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

@api.on_start
def broken(event):
    raise RuntimeError("queue unreachable")

try:
    with LifespanTestClient(api.app):
        pass
except RuntimeError as error:
    print("startup failed:", error)
print(api.runtime_state.status, repr(api.runtime_state.startup_error))
```

```text
start: direct my-project-key
startup failed: queue unreachable
failed RuntimeError('queue unreachable')
```



| Rule | `on_start` | `on_stop` |
| --- | --- | --- |
| Runs | After database, plugin, job, and router startup, before `ready` | First during shutdown |
| Order | Registration order | Registration order |
| A hook raises | Startup fails, and no stop hook runs | Logged; the next hooks run |
| Time limit | None | All stop hooks share `shutdown_timeout_seconds` (default `5.0`) |



A cancelled or slow stop hook is also logged to `stackemic.runtime.lifecycle`. Plain functions run in a daemon thread, so a blocked one cannot hold the process open.

A crash runs no stop hook. In an installed runtime, the next start reports it with `previous_exit="crash"`. There, a second stop forces the process to end within 5 seconds, and the hooks keep the reason of the first stop.

CLI commands of an installed application run no start or stop hooks, and start neither the node network nor the durable job worker. The runtime that serves the application owns them.

## Read why it started or stopped



| Event | Fields |
| --- | --- |
| `RuntimeStartEvent` | `reason`, `app_name`, `runtime_id`, `previous_runtime_id`, `previous_exit` (`"clean"`, `"crash"`, or `None`) |
| `RuntimeStopEvent` | `reason`, `app_name`, `runtime_id` |



The `runtime_id` and `previous_*` fields are set only inside an installed application runtime ([Runtime Tools and DevTools](09-runtime-tools.md)).



| Start `reason` | Meaning |
| --- | --- |
| `direct` | A plain ASGI server or test client started the application |
| `client` | A CLI, MCP, or ASGI launcher started the installed runtime |
| `upgrade` | The previous runtime stopped for a replacement (`upgrade_handoff`) |
| `supervisor_autostart` | The login or boot supervisor started it without a client request |
| `supervisor_request` | The supervisor started it for a client |
| `crash_restart` | The supervisor restarted it after a crash |





| Stop `reason` | Meaning |
| --- | --- |
| `shutdown` | The ASGI server or test client ended the lifespan |
| `signal` | The installed runtime received `SIGTERM` or `SIGINT` |
| `runtime_stop` | `stackemic runtime stop`, `runtime service install` or `uninstall`, or a migration stopped it |
| `upgrade_handoff` | A newer installed version replaced it |
| `job_runtime_failed` | The durable-job runtime failed and cannot restart in this process |



In a merged child application (`apps_modes={"child": "merge"}`), hooks run in the root lifespan with the root's events: child start hooks before the root's, child stop hooks after. A preserved child runs its hooks in its own lifespan, on its own database, with the root's reasons and its own `app_name`.

## Choose the runtime mode

`mode="auto"` is the default. It fails closed to production: it gives `dev` only when the first non-empty of `STACKEMIC_MODE`, `STACKEMIC_ENV`, `APP_ENV`, and `ENV` says `dev`, `development`, or `local`. A non-empty `CI`, `GITHUB_ACTIONS`, or `PYTEST_CURRENT_TEST` always gives production.

Production defaults disable all runtime tools. Development defaults enable health/readiness plus devtools/artifacts over loopback only:

```text
/_stackemic/health      /_stackemic/ready
/_stackemic/artifacts   /_stackemic/devtools/view   /_stackemic/runtime
```

There is no built-in metrics endpoint. To choose these routes per deployment, see [Runtime Tools and DevTools](09-runtime-tools.md).

## Choose what startup does with the schema



| `schema_management=` | Default in | What a start does |
| --- | --- | --- |
| `SchemaManagementConfig(mode="bootstrap")` | Development | Applies the revision files, or builds the tables from the models |
| `SchemaManagementConfig(mode="verify")` | Production | Writes nothing. Refuses a database that is not at the heads |



`bootstrap` in production raises `Development schema bootstrap is forbidden in production; ...`. The errors of a refused start are in [Schema Management Reference](../10-reference/11-schema-management.md). The steps to reach production are in [Schema Lifecycle](05-schema-lifecycle.md).

## Connect a frontend or a self-started server

Pass the required project key as `Stackemic("my-project-key", ...)` and use that same key as `projectKey` in the Vite plugin for local frontend DX. Read artifacts from `http://<backend>/_stackemic/artifacts` only for explicit sync/export flows; do not pass a manifest file. See [Serve and sync client artifacts](../06-capabilities/11-client-artifacts.md).



| The runtime records | What it is |
| --- | --- |
| `project_key` | The first argument of `Stackemic` |
| `project_root` | The directory of `alembic.ini` and `migrations/` |
| `runtime_origin` | The loopback address of a server that you start yourself. An installed runtime registers its own. |



## Next steps

- [Install Stackemic](../01-start/01-install.md)
- [Schema Lifecycle](05-schema-lifecycle.md)
