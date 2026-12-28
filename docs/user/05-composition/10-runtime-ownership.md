# App Runtime Guide

One `Stackemic(...)` object owns routes, the database session, and the lifecycle. Your services own side effects, such as a render, a queue, or an external call.

## The runtime boundary

An endpoint is the bridge between Stackemic and your service.

```text
caller ──▶ Stackemic: route, auth, validation, Session, commit
                 │
                 ▼
           your endpoint ──self.ctx.renderer──▶ your service
```

```python title="app.py"
from stackemic import BaseModel, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite

class Renderer:  # your service: it owns the side effects
    def start(self):
        print("renderer: start")

    def stop(self):
        print("renderer: stop")

    def render(self, title: str) -> str:
        return f"<h1>{title}</h1>"

class Report(Stack(BaseModel)):  # your data: Stackemic owns the Session
    __tablename__ = "reports"
    title: str
    html: str = ""

    def get(self):
        return Session.query(Report).all()

    @POST(autostart="renderer")  # starts the "renderer" service before the first call
    def publish(self, title: str):
        report = Report(title=title, html=self.ctx.renderer.render(title))
        Session.add(report)
        Session.flush()  # assigns the id
        return report

api = Stackemic(
    "reports",
    stacks=[Report],
    database=SQLite("reports.db"),
    ctx={"renderer": Renderer()},
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
    startup_report="off",  # quiet output for this page
    request_logging=False,
)
app = api.app
```

```python title="main.py"
from stackemic.tooling.testing.helpers import LifespanTestClient

from app import Report, api, app

with LifespanTestClient(app) as client:
    print("ready")
    print(client.get("/reports").json())
    print(client.post("/reports/publish", json={"title": "Q4"}).json()["html"])
    print(api.stack(Report).publish(title="Q5").title)
    print("shutting down")
```

```text
ready
[]
renderer: start
<h1>Q4</h1>
Q5
shutting down
renderer: stop
```

`uvicorn app:app` serves HTTP.

- Pass processes, queues, and external tools in `ctx=`, not in model rows.
- The endpoint commits when its body succeeds, so the service returns data and the endpoint persists it: see [Session and Database](../04-basics/03-session-and-database.md).

## Start a service on first use

`autostart="renderer"` names a `ctx` service. Above, `start()` runs on the first call of `publish`, not for `get`. `stop()` runs at shutdown.



| Setting | Values | Default | Effect |
| --- | --- | --- | --- |
| `autostart` | A service name or a list of names | none | Starts each service, in order, before the endpoint opens its session. |
| `autostart_scope` | `"root"`, `"application"`, `"tenant"`, `"workspace"`, `"principal"` | `"application"` | Selects which identity shares one start. |
| `start()` | Sync or async method | required | Runs once per scope. |
| `stop()` | Sync or async method | optional | Runs at shutdown, in reverse start order. |



Rules: [Endpoint Decorators and Autostart](../10-reference/03-endpoint-decorators-and-autostart.md). For application start and stop work, use `api.on_start` and `api.on_stop`: see [Runtime Bootstrap](../09-operate/06-bootstrap.md).

## Call endpoints from Python

`api.stack(Report).publish(title="Q5")` in `main.py` runs the route in the same process, with auth, validation, and a `Session`. Without a `principal=`, a route that requires identity refuses the call. In async code, use `await api.astack(Report).publish(title="Q6")`.

From another process or machine, use HTTP on `api.app`, MCP, or the CLI. `api.app` has no `.stack(...)`.

## One runtime per installed application

A package installs an application with a `stackemic.apps` entry point. It runs as one persistent service for its CLI, MCP, and ASGI launchers.

```text
CLI ─┐                    ┌──▶ runtime service: HTTP, MCP, jobs, network
MCP ─┼──▶ installed app ──┤
ASGI ┘                    └──▶ warm CLI workers: one command at a time
```

- The runtime service loads the canonical file export of `app.py` (flat layout) or the module that the entry point names (`src` layout). It builds one object graph.
- Runtime identity is `(OS account, app name, runtime profile)`. Workspace paths never participate in runtime-home selection.
- An editable checkout gets its own `dev-<checkout>` profile. `STACKEMIC_RUNTIME_PROFILE` selects one: see [Production](../09-operate/03-production.md).
- One runtime at most uses each SQLite file.
- There is no idle reconstruction cycle: every launcher with the same installed fingerprint reuses the running service.

A CLI command runs in a worker:



| Part | Runtime service | CLI worker |
| --- | --- | --- |
| `on_start` and `on_stop` hooks | run | do not run |
| Durable job worker | runs jobs | no: jobs stay pending until the service claims them |
| Node network | runs | no: `self.network.running` is `False` |
| `autostart` endpoints | work | serve them through HTTP or MCP instead |



A network member that needs live peers raises `NetworkNotRunningError` in a worker. Serve those
endpoints through HTTP or MCP from the runtime service, or set `run_in="service"` on the command
([Typer](../08-adapters/04-typer.md), section "Choose the process of a command").

## When clients start a cold application together

One client owns the startup attempt (a generation). All clients get the same runtime ID and loopback endpoint, after authenticated readiness and schema checks pass.

```text
client A ── owns startup ──▶ runtime starts ──▶ ready ──▶ A, B, C connect
client B ── waits ─────────────────────────────────┘
client C ── waits ─────────────────────────────────┘
```

- If the application fails to start, every waiter receives the cause.
- If the owner fails for a reason of its own, or disappears, one waiter starts a new generation. Stackemic checks both the PID and the process start time.
- The startup error names the `code`, the generation, the owner process, the state, the wait time, the cause, and the service log. Keep that evidence before you change runtime files. Do not raise the startup timeout, delete the runtime cache, or kill an unverified process. Status and stop commands: [Runtime Tools and DevTools](../09-operate/09-runtime-tools.md).

The FastMCP relay, which an MCP client starts, resolves a new runtime target only when the runtime refuses its current one, and refreshes only the private runtime-control token. Caller-supplied application credentials remain unchanged. If the server disappears or its authentication contract changes, reconnection fails closed: see [Security](../09-operate/02-security.md).

## Fix runtime errors



| You see | Why | Do this |
| --- | --- | --- |
| `ValueError: File-backed schema verification requires an explicit absolute existing project_root.` | The mode is `prod`, also when `auto` resolves to it. | Development: `mode="dev"`. Production: `project_root=` and migrations. |
| `RuntimeError: Managed execution is unavailable outside the Stackemic ASGI lifespan.` | `api.stack` was called before startup. | Call it while the application runs. |
| 503 `endpoint_autostart_unavailable` | The service is missing from `ctx` or has no `start()`. | Add the service under that name. |
| 503 `endpoint_autostart_failed` | `start()` raised. It stays failed for this runtime generation. | Fix the cause, then restart. |
| 503 `endpoint_autostart_identity_missing` | A tenant, workspace, or principal scope has no identity. | Authenticate the caller, or widen the scope. |
| 503 `request_timeout` | `start()` passed the request deadline. | Retry. The next call starts it again. |
| `database_owned_by_other_runtime` | Another runtime uses the SQLite file. | Stop it, or give each profile its own database. |
