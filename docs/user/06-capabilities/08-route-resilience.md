# Route Resilience

Route resilience limits how long a call takes and how many calls a route runs at once.
Use it to stop a slow handler from holding callers, sessions, and workers. It applies to
HTTP, MCP, CLI, streaming, and in-process calls.

## Give a route a deadline

```python title="app.py"
import anyio

from stackemic import BaseModel, POST, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient

class Report(Stack(BaseModel)):
    __tablename__ = "reports"

    @POST(auth=False, resilience={"timeout_seconds": 0.5, "max_concurrency": 1})
    async def build(self, seconds: float):
        await anyio.sleep(seconds)
        return {"built_in": seconds}

api = Stackemic("reports", stacks=[Report], database=SQLite(":memory:"), mode="dev")

def show(response):
    body = response.json()
    print(response.status_code, body if response.is_success else body["detail"]["message"])

if __name__ == "__main__":
    with LifespanTestClient(api.app) as client:
        show(client.post("/reports/build", json={"seconds": 0.1}))
        show(client.post("/reports/build", json={"seconds": 2}))
```

```text title="python app.py (log lines omitted)"
201 {'built_in': 0.1}
503 Request timed out: Report.build passed its 0.5 s request deadline
```

The `503` has the code `request_timeout`, and its transaction rolls back.

## Limit calls that run at once

`max_concurrency=1` makes a second call wait. The wait counts against the deadline of that call.
Send two calls at once (add `from concurrent.futures import ThreadPoolExecutor`):

```python title="app.py, inside the with block"
with ThreadPoolExecutor() as pool:
    calls = [pool.submit(client.post, "/reports/build", json={"seconds": 0.4}) for _ in range(2)]
for response in sorted((call.result() for call in calls), key=lambda r: r.status_code):
    show(response)
```

```text title="Output"
201 {'built_in': 0.4}
503 Request timed out: Report.build passed its 0.5 s request deadline
```

The second call waited 0.4 s, so only 0.1 s remained for its handler. A call that gets no slot
before its deadline fails with `concurrency_limit_exceeded` instead. A `def` handler keeps its
slot until it returns, even after its deadline (add `import time`):

```python title="Add to Report"
@POST(auth=False, resilience={"timeout_seconds": 0.2, "max_concurrency": 1})
def render(self):
    time.sleep(1)
```

```python title="app.py, inside the with block"
for _ in range(2):
    response = client.post("/reports/render")
    print(response.status_code, response.json()["detail"]["code"])
```

```text title="Output"
503 request_timeout
503 concurrency_limit_exceeded
```

The limit counts calls in one process. All transports of that application share it.

## Stop a synchronous handler

Stackemic cannot stop the thread of a `def` handler. The handler must check for a stop between its
steps.

```python title="Add to Report"
@POST(auth=False, resilience={"timeout_seconds": 0.5})
def export(self, rows: int):
    done = 0
    try:
        for _ in range(rows):
            self.raise_if_cancelled()  # stop between two steps
            time.sleep(0.2)
            done += 1
    except Exception as exc:  # undo outside effects here
        print(f"stopped after {done} rows: {type(exc).__name__}")
        raise
    return {"done": done, "seconds_left": round(self.remaining_seconds, 1)}
```

```python title="app.py, inside the with block"
show(client.post("/reports/export", json={"rows": 1}))
response = client.post("/reports/export", json={"rows": 10})
print(response.status_code, response.json()["detail"]["details"])
time.sleep(0.5)  # let the detached handler reach its check
```

```text title="Output"
201 {'done': 1, 'seconds_left': 0.3}
503 {'operation': 'Report.export', 'timeout_seconds': 0.5, 'execution': 'detached'}
stopped after 3 rows: RequestTimeoutError
```

A *detached* handler outlives the answer and stops at its next check:

```text
caller  ── request ──▶ deadline ──▶ 503 request_timeout
worker  ── handler runs ──────────────▶ raise_if_cancelled() ──▶ rollback
```

| On `self` | Value |
| --- | --- |
| `raise_if_cancelled()` | Raises `RequestTimeoutError` after the deadline. Raises `ExecutionCancelledError` after a client disconnect or a shutdown |
| `cancelled` | `True` after any of these events |
| `remaining_seconds` | Seconds before the deadline, or `None` without a deadline |

## What happens to the work at the deadline



| Handler | `execution` in the details | The handler | Its transaction |
| --- | --- | --- | --- |
| `async def` | `"cancelled"` | Stops at its next await point | Rolls back |
| `def` | `"detached"` | Runs until it returns or checks for a stop | Rolls back when the handler returns |
| `def` inside a SQLite statement | `"detached"` | The statement fails with `sqlite3.OperationalError: interrupted` | Rolls back at once and frees the write lock |



A client disconnect or a shutdown also interrupts a running SQLite statement, but not a wait
for a lock. A transaction with no running statement keeps its write lock until the handler returns.

- Commits made before the deadline stay.
- After the deadline or a stop, `Session.commit()` raises, also when a `before_commit` callback causes the stop.
- Uncommitted work rolls back, also when the handler catches the error.
- A commit on a raw database session skips this check.

## A deadline during the commit

The deadline and the commit have one winner. Stackemic decides it immediately before the managed
commit starts. So the answer of a call always says what the managed transaction did:

```text
deadline first   handler ──▶ deadline ──▶ 503 request_timeout    rollback, nothing stored
commit first     handler ──▶ commit starts ──▶ deadline ──▶ commit ends ──▶ the result, stored
```



| The deadline passes | The caller gets | The managed transaction |
| --- | --- | --- |
| While the handler runs, or while its last rows wait for the write lock | `503` `request_timeout` | Rolls back |
| After the commit started | The result of the handler, or the error of the commit | Is stored, or rolls back with that error |



- A call can thus end later than its deadline by the time of its commit.
- A retry after `request_timeout` does not repeat a write of the managed transaction.
- Rows that the handler stored with its own `Session.commit()` before the deadline stay stored, also
  when the call then answers `request_timeout`. Give an endpoint that commits in steps an idempotent
  design, or let the runtime own its single commit.

## Choose where the deadline comes from

The first `timeout_seconds` in this order wins. It replaces `request_timeout_seconds`, so it can be
shorter or longer. Each `resilience` field is resolved on its own.



| Source | Declared as | Applies to |
| --- | --- | --- |
| The route | `@POST(resilience={"timeout_seconds": 120})` | That route |
| The model or Stack class | `__resilience__ = {"timeout_seconds": 120}` | Its routes and private methods |
| The application | `policy_defaults={"resilience": {"timeout_seconds": 60}}` | All routes and private methods |
| The application fallback | `Stackemic(..., request_timeout_seconds=30.0)` | All routes and private methods |



A private method that a plugin calls gets its deadline from the class or the application
([Configure plugin activation and scope](../03-guides/01-plugin-activation.md)). In a merged application, a child route uses
the settings of the child.

| Call | The deadline covers |
| --- | --- |
| Non-streaming | The wait for a slot, the session, the policies, the handler, and the start of the commit |
| Streaming | The time until the response is ready, so it does not cut a slow source. The session and the slot stay in use until the stream ends |

## Find a detached worker

A detach at a deadline or a caller cancel logs the warning `stackemic.sync_workers.detached` with `operation`, `reason`
(`deadline` or `caller_cancelled`), and the `stack` of the thread. A shutdown waits
`shutdown_timeout_seconds`, then lists the workers that still run:

```text
stackemic.sync_workers.shutdown_incomplete: 1 synchronous worker(s) still run after the 0.3 s shutdown budget:
Report.render on thread stackemic-sync-worker, detached (deadline) 0.32 s ago:
  File ".../threading.py", line 1044, in _bootstrap
  ...
```

Its log record also has `active_sync_workers` and a `sync_workers` list (`operation`, `thread`,
`detached_reason`, `detached_seconds`, `stack`). While the application runs, `/_stackemic/health`
and `/_stackemic/ready` report the workers. In `prod` mode, enable these routes first
([Production](../09-operate/03-production.md)).

```json
{"sync_workers": {"limit": 64, "active": 1, "detached": 1,
                  "oldest_detached_seconds": 0.012015157990390435}}
```

With `network=Network(...)`, readiness also reports `network.state`: `joined`, `not_joined`,
`membership_invalid` (with `network.reason`), or `stopped`. A node that has not joined is ready.

## Stop calling a failing dependency

A circuit breaker stops calls to a function after repeated failures. Install it with
`uv add "stackemic[production]"`, then decorate a `def` or `async def` function.

```python title="breaker.py"
from stackemic.resilience import CircuitBreakerError, circuit_breaker

@circuit_breaker(name="billing", failure_threshold=2, recovery_timeout=30)
def charge():
    raise ConnectionError("billing is down")

for _ in range(3):
    try:
        charge()
    except CircuitBreakerError:
        print("circuit open: charge() did not run")
    except ConnectionError as exc:
        print("charge() ran:", exc)
```

```text title="python breaker.py"
charge() ran: billing is down
charge() ran: billing is down
circuit open: charge() did not run
```

| Argument | Default | Effect |
| --- | --- | --- |
| `name` | The qualified function name | Name of the circuit |
| `failure_threshold` | `5` | Failures in a row that open the circuit |
| `recovery_timeout` | `30` | Seconds before a trial call is allowed |
| `expected_exception` | Every `Exception` | Exception type that counts as a failure |
| `fallback_function` | None | Called with the same arguments while the circuit is open; `async def` for an `async def` function |

Without the package (`CIRCUITBREAKER_AVAILABLE` is `False`), `circuit_breaker` raises
`ImportError`. Catch `CircuitBreakerError` in the endpoint, or the caller gets a `500`.

## Options



| Option | Where | Default | Effect |
| --- | --- | --- | --- |
| `timeout_seconds` | `resilience` | None | Deadline; finite number above 0 |
| `max_concurrency` | `resilience` | No limit | Calls that run at once per route; integer above 0 |
| `enabled` | `resilience` | `True` | `False` leaves only `request_timeout_seconds`. `resilience=False` does the same |
| `request_timeout_seconds` | `Stackemic` | `30.0` | Deadline without `timeout_seconds` |
| `shutdown_timeout_seconds` | `Stackemic` | `5.0` | Time that shutdown waits for work |
| `sync_worker_limit` | `Stackemic` | `64` | Threads for `def` handlers, detached ones included |



## Failures

| You see | Why | Do this |
| --- | --- | --- |
| `503` `request_timeout`: `Request timed out: Report.build passed its 0.5 s request deadline` | The handler took too long | Raise `timeout_seconds` or shorten the work |
| `503` `concurrency_limit_exceeded`: `Route concurrency capacity was not available before the request deadline` (details `route_id`, `max_concurrency`) | All slots of the route stayed busy | Raise `max_concurrency` or add processes |
| `503` `concurrency_limit_exceeded`: `Synchronous execution worker capacity is exhausted` | All `sync_worker_limit` threads are busy. The call fails without waiting | Find detached workers, or raise the limit |
| `503` `execution_cancelled` | The client disconnected or the application stops | Send the request again |
| Startup error: `resilience contains unsupported fields: ...` | A field is not in the options table | Remove it |
| Startup error: `resilience.timeout_seconds must be a finite number > 0`, `resilience.max_concurrency must be an integer > 0`, or `resilience.enabled must be a boolean` | Wrong value | Give the type in the options table |
| Startup error: `request_timeout_seconds must be > 0`, `shutdown_timeout_seconds must be > 0`, or `sync_worker_limit must be > 0` | Wrong `Stackemic` value | Give a positive number |
| `SQLiteBusyTimeoutWarning` | The SQLite lock wait reaches `request_timeout_seconds` | See [SQLite Options](../10-reference/05-sqlite-options.md) |

A driver can turn a cancellation into its own exception. If no error mapping classifies it after
the deadline or a stop, the answer is `request_timeout` or `execution_cancelled`, not `500`. A
Stackemic client with `retry_attempts` retries a `503` by default for `GET`, `HEAD`, `OPTIONS`, `PUT`, and
`DELETE`; the first handler can still run.

## Next steps

- [Streaming and WebSockets](09-streaming-and-websockets.md)
- [Production](../09-operate/03-production.md)
