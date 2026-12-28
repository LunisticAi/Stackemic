# Worker pools

> **Experimental.** You can use this feature, but its interface and its behavior can change in any
> release. Read the release notes before you upgrade.

A worker pool runs the endpoints that you choose in separate Python processes. You declare the
pools in one file, `workers.py`, next to `app.py`. Endpoint code, routes, callers, and generated
clients stay the same, and an application without `workers.py` has no pool.

Python runs the code of one process on one core at a time, because threads take turns on the
interpreter lock (the GIL). When many callers ask for heavy Python work at the same time, they wait
for each other. Four workers do that work on four cores.



| Your endpoint | Use a pool? |
| --- | --- |
| Heavy Python work, many callers at the same time | Yes |
| Heavy Python work, one caller at a time | No. One call does not become faster. |
| Waits for a network, a model server, or a subprocess | No. Python lets other calls run during the wait. |
| Short reads and writes | No. The trip to the worker costs more than it gains. |



This test sends 16 callers without a pause to an endpoint with 30 ms of Python work. Your numbers
depend on your code and your machine:



| Workers | Calls per second |
| --- | --- |
| No pool | 30 |
| 1 | 28 |
| 2 | 57 |
| 4 | 117 |



## Run an endpoint in a pool

You need a working application with a database file, see [Install Stackemic](../01-start/01-install.md).
Create this `app.py`. The endpoint counts prime numbers in plain Python:

```python title="app.py"
import os

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite

def count_primes(limit: int) -> int:
    return sum(all(n % d for d in range(2, int(n**0.5) + 1)) for n in range(2, limit))

class Reports(Stack(BaseModel)):
    @GET("primes")
    def primes(self, limit: int) -> dict[str, int]:
        return {"primes": count_primes(limit), "pid": os.getpid()}

api = Stackemic(
    "reports",
    stacks=[Reports],
    database=SQLite("reports.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
```

Add `workers.py` in the same folder. It imports `api` and gives the endpoint four processes:

```python title="workers.py"
from app import api

api.workers.pool("reports", endpoints=["Reports.primes"], processes=4)
```

In a `src` layout, both files are in the package, and the import is `from <package>.app import api`.

Start the server from the same folder:

```bash
uv run stackemic run app:app
```

The startup report has a new row:

```text
  Workers    reports (4 processes, 1 endpoint)
```

Now call the endpoint with eight callers at the same time:

```python title="call.py"
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

def call(_: int) -> dict:
    url = "http://127.0.0.1:8000/reports/primes"
    return httpx.get(url, params={"limit": 200_000}, timeout=60).raise_for_status().json()

started = time.perf_counter()
with ThreadPoolExecutor(8) as callers:
    answers = list(callers.map(call, range(8)))
print("answer:", answers[0]["primes"])
print("processes:", len({answer["pid"] for answer in answers}))
print(f"seconds: {time.perf_counter() - started:.1f}")
```

Run it in a second terminal with `uv run --with httpx python call.py`:

```text
answer: 17984
processes: 4
seconds: 0.5
```

Four processes shared the eight calls. Without `workers.py`, the same script prints `processes: 1`
and `seconds: 2.1` on the same machine.

## What happens in one call

The main process keeps the network side: identity, permissions, rate limits, and validation. A
refused call never reaches a worker. The worker runs your method and holds its transaction. It
commits only after the main process finished its last checks.

```mermaid
sequenceDiagram
    participant C as Caller
    participant M as Main process
    participant W as Worker
    C->>M: Request
    M->>M: Identity, permissions, limits, validation
    M->>W: Call
    W->>W: Run the method, keep the transaction open
    W->>M: Result
    M->>M: Last policies
    M->>W: Commit
    W->>M: Committed, changed rows
    M->>M: Update live pages, wake jobs
    M->>C: Answer
```

A call from one endpoint to another stays in the same process and in the same transaction, also when
the other endpoint belongs to another pool. A private method runs in the process of its caller.

## Declare a pool

```python
api.workers.pool(
    "reports",
    endpoints=["Reports.*"],
    processes=4,
    queue_limit=64,
    start_timeout_seconds=60.0,
)
```



| Argument | Meaning |
| --- | --- |
| name | The name of the pool in the startup report, the status, and the errors. Each name occurs once. |
| `endpoints` | `"Reports.primes"` for one endpoint, `"Reports.*"` for all endpoints of a class, `"*"` for all endpoints. |
| `processes` | Number of workers, at least 1. Each worker runs one call at a time. |
| `queue_limit` | Number of calls that can wait for a free worker. The default is 64, and `0` refuses a call when all workers are busy. |
| `start_timeout_seconds` | Time for a worker to load the application. The default is 60. |



A wrong declaration stops the server at startup: an unknown endpoint, one endpoint in two pools, a
repeated name, a pool without endpoints, or a `workers.py` without a pool.

Some endpoints always run in the main process: WebSockets, and endpoints that use `watchers` or the
node network. A selector with `*` leaves them there, and the startup report names them. A selector
that names one of them exactly fails at startup.

### Where pools start



| Application | Pools |
| --- | --- |
| Served with `stackemic run`, `uvicorn`, or as an installed application | Started with the server |
| CLI command | None. The command already has its own process. |
| Merged application | The root `workers.py` selects the endpoints of the child. The `workers.py` of the child is not read. |
| Preserved application | The child has its own `workers.py` and its own pools. |
| SQLite in memory | None. Another process cannot see that database, so every endpoint runs in the main process. The startup report says so. |



## What works in a worker

Most services work without a change. Some of them do their work in the main process, and the worker
asks for it:



| In your method | In a worker |
| --- | --- |
| `Session`, vectors, files | Work in the worker |
| `self.live.publish` and row changes | Reach the subscribers of the main process, row changes after the commit |
| `self.jobs` | The job is saved in the transaction of the call and runs in the main process |
| `Embeddings` | The main process computes them, so there is one copy of the model |
| `InMemoryCache` | One cache, in the main process, for all workers |
| `self.events.emit` | Handlers that `app.py` registers run in the worker. Handlers added after the start run in the main process. |
| `self.request` | A copy of the request |
| `self.watchers`, `self.factories.refresh`, `self.live.subscribe`, calls to other nodes | Refused with a clear error |
| Module variables and `ctx` objects | One copy in each process |



Arguments and results travel between processes with `pickle`. An open file, a lock, or a function
defined inside another function cannot travel and gives `worker_value_not_transferable`.

Policies of the `post` stage run in the main process, after the method. In a pool they get no database
session, and they must return a new result instead of changing the one that they receive.

`current_worker()` tells which process runs the code. It returns `None` in the main process:

```python
from stackemic.workers import current_worker

worker = current_worker()
print("main" if worker is None else f"{worker.pool} {worker.index}")
```

## Share state between workers

A module variable is a separate copy in each process. A change in one worker does not reach the
others. Keep the shared value in a database row, and use the variable only as a cache.

This example publishes a new version of an index. Each worker keeps the loaded index and reloads it
when the number in the row changes:

```python title="app.py"
from sqlalchemy import update
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, mapped_column

# Each process has its own copy of this variable: the generation it has read, and the data.
_loaded: tuple[int, list[str]] = (0, [])

def load_index(generation: int) -> list[str]:
    return [f"document {generation}.{number}" for number in range(3)]

class IndexState(Stack(BaseModel)):
    __tablename__ = "index_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    generation: Mapped[int] = mapped_column(Integer, nullable=False)

    @POST("publish")
    def publish(self) -> dict[str, int]:
        if Session.get(IndexState, 1) is None:
            Session.add(IndexState(id=1, generation=0))
            Session.flush()
        Session.execute(
            update(IndexState)
            .where(IndexState.id == 1)
            .values(generation=IndexState.generation + 1)
        )
        return {"generation": Session.query(IndexState.generation).scalar()}

    @GET("documents")
    def documents(self) -> dict:
        global _loaded
        generation = Session.query(IndexState.generation).scalar() or 0
        if _loaded[0] != generation:
            _loaded = (generation, load_index(generation))
        return {"generation": generation, "documents": _loaded[1]}

api = Stackemic(
    "shared-state",
    stacks=[IndexState],
    database=SQLite("state.db"),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
```

```python title="workers.py"
from app import api

api.workers.pool("index", endpoints=["IndexState.documents"], processes=4)
```

```python title="call.py"
import httpx

with httpx.Client(base_url="http://127.0.0.1:8000/index_state", timeout=60) as client:
    for _ in range(2):
        print(client.post("/publish").raise_for_status().json())
        print(client.get("/documents").raise_for_status().json())
```

Start the server, then run `call.py`. Every worker sees the new version immediately after the commit:

```text
{'generation': 1}
{'generation': 1, 'documents': ['document 1.0', 'document 1.1', 'document 1.2']}
{'generation': 2}
{'generation': 2, 'documents': ['document 2.0', 'document 2.1', 'document 2.2']}
```

The `UPDATE` adds one inside the database, so two simultaneous calls lose no change. A rollback
publishes nothing.

## Streams

A stream runs in the pool and keeps its worker until it ends. Four open streams fill a pool of four
workers, and other calls then wait. Give long streams their own pool, or limit them with
`resilience={"max_concurrency": 2}`. The startup report warns when streams can fill a pool. See
[Streaming and WebSockets](09-streaming-and-websockets.md).

## Errors and retries



| Code | Status | Meaning | Retry? |
| --- | --- | --- | --- |
| `worker_pool_busy` | 503 | No worker became free: the queue is full, or the deadline passed in the queue | Yes |
| `worker_crashed` | 503 | The worker stopped before the commit. Nothing was saved. | Yes |
| `worker_outcome_unknown` | 500 | The worker stopped during the commit. The data can be saved or not. | Only with an idempotency key |
| `worker_value_not_transferable` | 500 | An argument or a result cannot travel between processes | No, change the endpoint |
| `unavailable_in_worker` | 500 | The method uses a service that exists only in the main process | No, take the endpoint out of the pool |
| `request_timeout` | 503 | The call passed its deadline | As without a pool |



Stackemic never repeats a call by itself. When the deadline of a call passes, the method first gets the
request to stop. After 2 seconds the process is stopped and a new one replaces it. A crashed worker is
replaced too.

An HTTP caller that leaves does not stop its call. The call keeps its worker until it ends or passes
its deadline, so give a slow endpoint a short `resilience={"timeout_seconds": 10}`. A stream stops when
its reader leaves.

With [Idempotency](../07-plugins/05-idempotency.md), a retry does not write twice.

## Memory and capacity

Each worker loads the full application. A small application adds about 90 MB for each worker; large
imports add more. Measure your own application before you choose a number, and start with two workers.

`stackemic run --processes N` is a different option. It starts N complete servers, and each of them has
its own pools: `--processes 2` with a pool of four gives eight workers.



| You want | Use |
| --- | --- |
| More speed for a few heavy endpoints, one shared cache and one model | A pool in `workers.py` |
| More complete servers behind one port | `stackemic run --processes N` |



The status of an installed runtime shows the running, idle, and queued work of each pool, see
[Runtime Tools and DevTools](../09-operate/09-runtime-tools.md).

A relative database path such as `SQLite("reports.db")` belongs to the project root. The main process
and its workers must find the same root, else the server does not start. The error then asks you to set
`Stackemic(project_root=...)`.
