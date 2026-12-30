# Durable Jobs

A durable job runs work after the request that started it: an export, a report, a long
import. The job saves its progress in SQLite, so after a crash it resumes from its last
checkpoint. Use it for work that must not be lost.

## Run your first job

This job writes three chunks. It crashes once on purpose, and the second attempt resumes
where the first one stopped. Save the two files, then run `uv run python run.py`. Later
sections add to this `export.py`; run each of their scripts on a new `reports.db`.

```python title="export.py"
import asyncio

from stackemic import (
    GET,
    POST,
    BaseModel,
    JobsConfig,
    SchemaManagementConfig,
    Session,
    Stack,
    Stackemic,
    job,
)
from stackemic.databases import SQLite

CHUNKS = ["a", "b", "c"]  # stands for a slow provider

class Runs(Stack(BaseModel)):
    __tablename__ = "runs"
    run_id: str
    output: str = ""

    @POST
    def start(self, run_id: str):
        Session.add(Runs(run_id=run_id))
        handle = self.jobs.enqueue(
            Runs.export, {"run_id": run_id}, idempotency_key=f"export:{run_id}"
        )
        return {"job_id": handle.id}

    @GET
    def show(self, run_id: str):
        return {"output": Session.query(Runs).filter_by(run_id=run_id).one().output}

    @job
    async def export(self, run_id: str) -> None:
        saved = self.job.resume_checkpoint
        done = saved.payload["done"] if saved else 0
        print(f"attempt {self.job.attempt} starts at chunk {done}")
        for index in range(done, len(CHUNKS)):
            if index == 2 and self.job.attempt == 1:
                raise RuntimeError("provider down")  # a simulated crash
            await asyncio.sleep(0.01)  # slow call: no Session is bound here
            async with self.job.checkpoint(f"chunk:{index}", {"done": index + 1}) as checkpoint:
                if checkpoint.apply:
                    Session.query(Runs).filter_by(run_id=run_id).one().output += CHUNKS[index]
        async with self.job.finish("succeeded", "done", {"chunks": len(CHUNKS)}):
            pass

api = Stackemic(
    "reports",
    stacks=[Runs],
    database=SQLite("reports.db"),
    jobs=JobsConfig(),
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
```

```python title="run.py"
import time

from export import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    job_id = client.post("/runs/start", json={"run_id": "demo"}).json()["job_id"]
    while (status := api.jobs.get(job_id)).state not in {"succeeded", "failed", "cancelled"}:
        time.sleep(0.1)
    print("state:  ", status.state)
    print("attempt:", status.attempt)
    print("result: ", status.result)
    print("row:    ", client.get("/runs/show", params={"run_id": "demo"}).json())
```

```text
attempt 1 starts at chunk 0
attempt 2 starts at chunk 2
state:   succeeded
attempt: 2
result:  {'chunks': 3}
row:     {'output': 'abc'}
```

The request only records the job; the worker runs it:

```text
POST /runs/start                        job worker
┌──────────────────────────┐            ┌─────────────────────────────┐
│ one transaction          │   commit   │ claim the job: take a lease │
│   Session.add(...)       │ ─────────▶ │ checkpoint 1: commit        │
│   self.jobs.enqueue(...) │            │ checkpoint 2: commit        │
└──────────────────────────┘            │ finish: commit, final state │
  rollback: no row, no job              └─────────────────────────────┘
```

A lease is a worker's claim on a job. It expires without renewal.

A job needs a file-backed SQLite database, `jobs=JobsConfig()` (or a mapping of the same
fields), and an `async def` with `@job` that calls `self.job.finish(...)` on every path.

Jobs are absent from HTTP, OpenAPI, CLI, MCP, Swagger, and generated clients: write your own
endpoint to show progress. Delivery is at least once.

### Options of `@job`

A `@job` method cannot also be a generator, an HTTP endpoint, a watch method, or a network
task.



| Option | Values | Default | Effect |
| --- | --- | --- | --- |
| `schedule` | `Cron(...)` or `Every(...)` | `None` | [Starts a job at each due time](#schedule-a-job); the method takes only `self` |
| `queue` | `"local"`, a queue name, `"node:<node-id>"` | `None`: local, or `"default"` with `Network(scope="network")` | [Where the job runs](#route-jobs-to-other-nodes) |
| `requirements` | A mapping | `None` | [What the job needs](#requirements-of-a-job) |
| `routing` | A strategy function | The strategy of the application | [Which runner takes the job](#which-runner-takes-a-job) |
| `max_running` | An integer of at least 1 | `None`: no limit | The most jobs of this operation that one job store runs at once |



A job with an expired lease does not count for `max_running`. On a network queue, each
runner applies the limit to the jobs that it claimed.

## Enqueue a job

`self.jobs.enqueue(operation, payload, idempotency_key=...)` writes the job in the current
transaction and returns a `JobHandle`. Add to `Runs`:

```python
@POST
def notify(self, address: str, key: str, fail: bool = False):
    handle = self.jobs.enqueue(Runs.deliver, {"address": address}, idempotency_key=key)
    if fail:
        raise RuntimeError("the request fails after the enqueue")
    return {"job_id": handle.id}

@job
async def deliver(self, address: str) -> None:
    async with self.job.finish("succeeded", "done", {}):
        Session.add(Runs(run_id=address, output="sent"))
```

```python title="outbox.py"
import time

from export import Runs, api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app, raise_server_exceptions=False) as client:

    def notify(**body):
        response = client.post("/runs/notify", json=body)
        answer = response.json()
        job_id = answer.get("job_id")
        print(response.status_code, job_id[:8] if job_id else answer["detail"]["message"])
        return job_id

    first = notify(address="ada@example.com", key="welcome:1")
    assert notify(address="ada@example.com", key="welcome:1") == first  # the same job
    notify(address="eve@example.com", key="welcome:1")  # same key, other payload
    notify(address="bob@example.com", key="welcome:2", fail=True)  # rolled back
    time.sleep(1)
    with api.database_runtime.session_local() as session:
        print("sent to:", [row.run_id for row in session.query(Runs)])
```

```text
201 9cc29f2d
201 9cc29f2d
500 idempotency_key is already reserved for different job work
500 the request fails after the enqueue
sent to: ['ada@example.com']
```

### Arguments



| Argument | Default | Effect |
| --- | --- | --- |
| `operation` | required | A mounted `@job` method, such as `Runs.export` |
| `payload` | required | A mapping of JSON values that fits the parameters of the method |
| `idempotency_key` | required | The same key and work give the same job |
| `max_attempts` | `JobsConfig.max_attempts` | Attempts for this job, at least 1 |
| `queue` | The queue of the operation | [Routed jobs](#route-jobs-to-other-nodes) |
| `requirements` | `None` | [What the job needs](#requirements-of-a-job). Replaces the decorator values key by key |
| `placement_timeout_seconds` | `None` | Routed jobs only: fail when no runner claims the job in time |
| `priority_seconds` | `None` (same as `0`) | Routed jobs only: [the order of offers](#order-move-and-offer-a-job-again) |



The `JobHandle` has `id`, `operation`, `idempotency_key`, `state`, `node_id`, and
`origin_node`.

### Idempotency keys



| You enqueue | You get |
| --- | --- |
| The same key, operation, and payload | The existing job, in any state |
| The same key with another operation or payload | `JobIdempotencyConflict` |
| The same key from another endpoint, user, tenant, or workspace | A separate job |
| The key of a finished job that was [deleted](#retention-of-finished-jobs) | A new job |



Keep keys under 150 characters. Stackemic adds a scope prefix, percent-encodes the key, and
limits the stored result to 255 characters.

### In async endpoints

In `async def`, use `await self.jobs.aenqueue(...)`: a worker thread writes the job row, in the
request transaction. A plain `enqueue()` there writes on the server event loop, which serves
nothing else meanwhile (`ServingLoopWriteWarning`).

Arguments and result are the same
([Session and Database](../04-basics/03-session-and-database.md)).

### Where you can enqueue

| Caller | Result |
| --- | --- |
| An endpoint | The job commits or rolls back with the request |
| A job, in `checkpoint()` or `finish()` | [A child job](#enqueue-a-job-from-a-job) |
| A trusted tenant scope | `PermissionError` |
| A script or test, outside a request | `RuntimeError: jobs.enqueue() requires an active managed Stackemic transaction or a durable job boundary` |
| A CLI command of an installed application | `pending` until the application runtime claims it; the CLI worker never runs jobs |

With `autostart="jobs"` on an endpoint, the worker is dormant: it starts at the first enqueue
from such an endpoint, and until then an enqueue from another endpoint fails.

## Follow and cancel a job

`self.jobs.get(job_id)` returns a `JobStatus`, or `None`. `self.jobs.cancel(job_id, reason=...)`
asks a job to stop. Add to `Runs`, and import `JobCancellationRequested` from `stackemic`:

```python
@POST
def start_load(self):
    return {"job_id": self.jobs.enqueue(Runs.load, {}, idempotency_key="nightly").id}

@POST
def stop(self, job_id: str):
    return {"state": self.jobs.cancel(job_id, reason="user request").state}

@GET
def progress(self, job_id: str):
    status = self.jobs.get(job_id)
    return {"state": status.state, "reason": status.cancel_reason, "result": status.result}

@job
async def load(self) -> None:
    try:
        for step in range(100):
            await asyncio.sleep(0.05)  # one slow page
            await self.job.raise_if_cancelled()
    except JobCancellationRequested as error:
        async with self.job.finish("cancelled", "stop", {"why": error.reason}):
            pass  # write your cleanup rows here
    async with self.job.finish("succeeded", "done", {}):
        pass
```

```python title="cancel.py"
import time

from export import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    job_id = client.post("/runs/start_load", json={}).json()["job_id"]
    time.sleep(0.3)
    print(client.post("/runs/stop", json={"job_id": job_id}).json())
    time.sleep(0.5)
    print(client.get("/runs/progress", params={"job_id": job_id}).json())
```

```text
{'state': 'running'}
{'state': 'cancelled', 'reason': 'user request', 'result': {'why': 'user request'}}
```

`jobs.get` and `jobs.cancel` do not check who enqueued the job: check ownership yourself.

### Job states



| State | Meaning | Next state |
| --- | --- | --- |
| `pending` | Waits for a worker | `running`, `cancelled`; a [routed job](#when-a-runner-fails) also `failed` |
| `running` | A worker holds the lease | `succeeded`, `cancelled`, `failed`, `retry` |
| `retry` | An attempt ended early; waits for the next one | `running`, `cancelled` |
| `succeeded`, `cancelled`, `failed` | Final | none |



An exception or a timeout gives `retry`, or `failed` on the last attempt. The delay before
attempt 2 is `retry_delay_seconds`, and it doubles for each later attempt.

After a process crash, the job stays `running` until its lease expires (`lease_seconds`,
60 by default). Then a worker starts the next attempt. After the last attempt, the job ends
`failed` with `JobLeaseExpired`.

### Cancel rules



| The job is | `jobs.cancel()` does |
| --- | --- |
| `pending` or `retry` | Ends it as `cancelled` at once |
| `running`, or routed and claimed (reads as `pending`) | Records the request; a runner learns it at its next renewal |
| Final, or unknown | Returns the status, or `None` |



A handler meets the request as `JobCancellationRequested` at `raise_if_cancelled()`,
`checkpoint()`, or a `finish()` other than `"cancelled"`. Catch it only to clean up: uncaught,
it also ends the job as `cancelled`.

A handler that reaches no such call is cancelled `cancellation_grace_seconds` after the next
lease renewal. From a job, call `self.jobs.cancel()` outside every `checkpoint()` and
`finish()` body; inside, the attempt fails with `JobStoreContended`.

### Status fields

`JobStatus` has these fields:

- `id`, `operation`, `idempotency_key` (the one you passed), `state`, `request_id`
- `attempt`, `max_attempts`, `result` (the payload of `finish(...)`, or `None`)
- `last_error_type`, `last_error_message`, `cancel_requested_at`, `cancel_reason`
- `checkpoint_sequence`, `checkpoint_id`, `checkpointed_at`, `lease_expires_at`
- `created_at`, `started_at`, `updated_at`, `completed_at`: Unix times, or `None`
- `node_id`, `origin_node`: [node IDs](#route-jobs-to-other-nodes), or `None`

Checkpoint payloads and lease tokens stay private. Return a reference to large output.

Each state change is also one event on the `jobs` topic of the live feed, with the job ID as
key and `state` and `operation` as data
([Streaming and WebSockets](09-streaming-and-websockets.md)).

## Save progress in a job

A later attempt skips the boundaries that committed. Job code has no bound `Session` while
awaiting a provider; only these three calls bind one:



| Boundary | Key | Body runs on a retry | Writes |
| --- | --- | --- | --- |
| `async with self.job.read() as session:` | None, records nothing | Always | Refused |
| `async with self.job.checkpoint(key, payload) as checkpoint:` | Unique in the job | Yes; write only when `checkpoint.apply` | Commit with the checkpoint |
| `async with self.job.finish(outcome, key, payload):` | Unique in the job | The terminal boundary | Commit with the final state |



### Boundary rules

- With `checkpoint.apply` false, the checkpoint already exists and the body has no `Session`.
- Keys are 1 to 255 characters. Another payload for a key raises `JobCheckpointConflict`.
- A payload is a JSON mapping of at most `checkpoint_payload_max_bytes`.
- A handler that returns without `finish()` fails the attempt with `JobProtocolError`.
- `Session.commit()` only flushes in a checkpoint or finish. In `read()`, it raises
  `JobProtocolError`.

The outcome of `finish()` is `"succeeded"`, `"cancelled"`, or `"failed"`. `"failed"` ends the
job with no retry; raise an exception to get a retry. Pass
`error={"type": "BadInput", "message": "..."}` to fill `last_error_*`. `finish()` ends the
handler.

`read()` runs on every attempt and sees the rows as they are. It takes no SQLite writer lock.
Read, decide, then write in a checkpoint or a finish.

### The `self.job` object



| Member | Content |
| --- | --- |
| `id` | The same on every attempt. Use it as the idempotency key of external calls |
| `attempt`, `max_attempts` | The current attempt, from 1 |
| `idempotency_key`, `origin_node` | The key you passed; the enqueuing node |
| `fence` | A string that differs for each attempt |
| `lease_expires_at`, `finished`, `resume_checkpoint` | Lease end; whether `finish` committed; the last receipt or `None` |
| `await raise_if_cancelled()` | Raises `JobCancellationRequested` after a cancel request |
| `await heartbeat()` | Renews the lease now; the worker already does it. Raises on a cancel request, too |



A receipt (`JobCheckpointReceipt`) has `id`, `job_id`, `sequence`, `key`, `payload`,
`attempt`, `created_at`, `kind`, `outcome`, and `apply`. Job code also has `self.ctx`, your
application context.

Fencing protects only the Stackemic database: an email or a payment sent before a crash is
sent again, so give the provider an idempotency key.

## Enqueue a job from a job

A child job that you enqueue in a checkpoint or finish body commits with that boundary. Add a child to `Runs`:

```python
@job
async def publish(self, run_id: str) -> None:
    async with self.job.read():
        size = len(Session.query(Runs).filter_by(run_id=run_id).one().output)
    async with self.job.finish("succeeded", "done", {}):
        print(f"publish {run_id}: {size} chunks")
```

Then replace `pass` in the `finish()` body of `export`:

```python
self.jobs.enqueue(Runs.publish, {"run_id": run_id}, idempotency_key=f"publish:{run_id}")
```

Add `time.sleep(1)` as the last line in the `with` block of `run.py`. On a new database, the
output contains:

```text
publish demo: 3 chunks
state:   succeeded
```

In a checkpoint, enqueue under `if checkpoint.apply:`. A body that fails or loses its lease rolls back, child included. A replay has `apply` false,
so the child exists once. A stack call through `api.astack(...)`, or a task that outlives the
body, is outside the boundary.

A child takes the same arguments as any job and gets the request ID of its parent. Its key
shares the scope of the endpoint that enqueued the parent, so do not repeat that key; a
scheduled parent has no scope.

## Schedule a job

`@job(schedule=...)` starts a job at each due time, with no endpoint and no external
scheduler. Add to `Runs`, and import `Cron` and `Every` from `stackemic`:

```python
@job(schedule=Cron("0 * * * *"))
async def hourly(self) -> None:
    async with self.job.finish("succeeded", "done", {}):
        Session.add(Runs(run_id="hourly"))

@job(schedule=Every(1))
async def heartbeat(self) -> None:
    async with self.job.finish("succeeded", "done", {}):
        Session.add(Runs(run_id="heartbeat"))
```

```python title="ticks.py"
import time

from export import Runs, api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app):
    time.sleep(3)
    with api.database_runtime.session_local() as session:
        print({row.run_id for row in session.query(Runs).all()})
```

```text
{'heartbeat'}
```

`heartbeat` ran. `hourly` did not: at first sight, a schedule only records the latest due time.



| Schedule | Meaning |
| --- | --- |
| `Cron("0 * * * *")` | Five fields: minute, hour, day of month, month, day of week. Accepts `*`, numbers, `1-5`, `*/15`, `1-30/5`, `1,15` |
| `Cron("30 2 * * *", timezone="Europe/Paris")` | An IANA time zone; the default is `"UTC"` |
| `Every(900)` | A fixed interval, at least 1 second, aligned to the Unix epoch: every quarter hour |



An invalid expression, time zone, or interval raises `ValueError`. In a `Cron`, weekday `0` and `7` are Sunday; names such as `MON` are refused. With both day of
month and weekday restricted, either one makes the day due. A time that a daylight-saving jump
skips does not run; a repeated time runs once.

### What happens to missed runs



| Situation | Behavior |
| --- | --- |
| First sight of a schedule, or a changed schedule | Records the latest due time and runs nothing |
| Several due times missed | One job, for the latest one |
| A scheduled job still waits to start | Later due times start nothing: at most one waits |
| The previous run is still running | The next one can start too; `max_running=1` keeps it `pending` |
| The database is busy | The loop skips the tick; the next tick fires the latest due time |
| Restart or two processes | A due time never starts two jobs |
| Stored due time ahead by more than `max_clock_drift_seconds` (0 without a network) | Reset; nothing starts |



The loop checks every second. The job has the idempotency key
`schedule:<due seconds>:<operation hash>`, and is [deleted](#retention-of-finished-jobs)
like any finished job.

### Schedules on several nodes



| Queue of the job | Where it runs | State table |
| --- | --- | --- |
| Local (default) | Once on **each** node | `_stackemic_job_node_schedules`, not replicated |
| A network queue, such as `@job(schedule=Every(3600), queue="runner")` | Once for the **network**, on a runner of that queue | `_stackemic_job_schedules`, replicated |



The network loop runs on one node, under a lease from the admin node, and moves if that node
stops. In a split network, only the side that reaches
the admin starts jobs ([Network tasks and leases](17-network-tasks-and-leases.md)).

## Route jobs to other nodes

With a node network ([Node Network](15-node-network.md)), a job can run on
another node. The origin keeps the job and its result, and a runner executes it:

```text
origin node                                    runner node
enqueue(..., queue="runner")                   Network(queues=("runner",))

  job row, queued    ─── new work waits ─────▶
                     ◀── asks for offers ─────
                     ─── offers, no payload ─▶
                     ◀── claims one job by ID
                     ─── the payload ────────▶  runs the job
  stores the result  ◀── final report ────────
```

### Pick the queue



| Queue | The job runs on |
| --- | --- |
| `"local"` (default) | This node |
| A name, matching `[a-z0-9][a-z0-9._-]{0,62}` | A runner that lists it in `Network(queues=...)` |
| `"node:<node-id>"` | Only that node |



Declare the queue on the operation, per deployment, or per call, in an application with
`network=Network(...)`:

```python
@job(queue="runner")  # 1. declared on the operation, in class Runner
async def run(self, run_id: str) -> None: ...

network = Network(..., scopes={Runner.run: "gpu"})  # 2. a deployment override

# 3. one call, in an endpoint of the same application
self.jobs.enqueue(Runner.run, payload, idempotency_key=key)  # the scope: "gpu"
self.jobs.enqueue(Runner.run, payload, idempotency_key=key, queue=f"node:{owner}")
self.jobs.enqueue(
    Runner.run,
    payload,
    idempotency_key=key,
    requirements={"labels": ["gpu"], "memory_bytes": 16 * 1024**3},
    placement_timeout_seconds=120,
    priority_seconds=60,
)
```



| Routing rule | Detail |
| --- | --- |
| The operation needs a network queue | On a local operation, a call `queue=` other than `"local"` raises `ValueError` |
| Runners declare the queue too | A runner claims only operations that its own configuration gives a network queue |
| Permissions decide who runs | The origin names who may claim in `claim_permissions`; the runner names whose jobs it runs in `job_permissions`. `queues` needs both |
| Requirements | A runner gets only jobs whose [labels](#requirements-of-a-job) are all in its `Network(labels=...)` |
| Attempts | The smaller of the job's and the runner's `max_attempts` |
| Tenants | A tenant scope cannot enqueue, so use runners whose certificate has no tenant |



A tenant request
starts only the local `embedded_index_sync` job of `Embedded` columns.

### Follow a routed job

On the origin, a routed job stays `pending` while it waits or is only claimed. `node_id` is
the runner, `attempt` counts claims, `result` arrives with the final report, and checkpoint
fields stay empty.

From any node, use these two calls ([Node Network](15-node-network.md)):

```python
status = await self.network.jobs.get(job_id, origin=handle.origin_node)
status = await self.network.jobs.cancel(job_id, origin=handle.origin_node, reason="user")
```

From another node, `cancel` needs a permission of the origin's `job_permissions`.

### When a runner fails



| Situation | Result |
| --- | --- |
| No claim after `placement_timeout_seconds` | `failed`, `Unplaceable`. The first claim ends the deadline |
| The runner stops reporting for `claim_lease_seconds` (default 60) | The job is queued again, with no placement deadline |
| The same, after `max_attempts` claims | `failed`, `NodeLost` |
| A stale runner comes back | The origin refuses its reports, and the runner cancels its attempt |
| During an upgrade, no runner mounts the operation | The job waits, or ends `Unplaceable` |



Across a node loss, execution is at least once.

### Requirements of a job

`requirements` says what a job needs. Declare it on the operation, or give it to one call:

```python
class Runner(Stack(BaseModel)):
    @job(queue="runner", requirements={"cpus": 2, "memory_bytes": 4 * 1024**3})
    async def render(self, run_id: str) -> None: ...

self.jobs.enqueue(Runner.render, payload, idempotency_key=key, requirements={"gpu": True})
```



| Key | Meaning | Value |
| --- | --- | --- |
| `cpus` | CPUs that the job uses | A number from `0` to `4096` |
| `memory_bytes` | Memory that the job uses | An integer from `0` to 2^50 |
| `gpu` | GPU slots that the job uses; `True` is one | A boolean, or `0` to `1024` |
| `gpu_memory_bytes` | Memory that the job uses on one graphics card | An integer from `0` to 2^50, with `gpu` at most `1` |
| `gpu_vendor` | The vendor of that card. Name it when the code runs only there, for example with CUDA | A text such as `nvidia`, `amd`, `intel`, or `apple`, together with `gpu_memory_bytes` |
| `labels` | Labels that the runner must carry | At most 32 names that match `[a-z0-9][a-z0-9._-]{0,62}` |



- The mapping is a JSON object: at most 16 KiB and 32 nested levels, with finite numbers.
- Stackemic reads these six keys. Other keys are for your admission object.
- A runner with `Network(capacity=...)` reserves `cpus`, `memory_bytes`, `gpu`, and
  `gpu_memory_bytes` while the job runs.
- The database keeps the requirements, so a job that resumes after a restart reserves again.
- A local job reserves too, and never waits for capacity. Its call accepts only those keys and
  `gpu_vendor`; another key raises `ValueError`. It ignores the other keys of its decorator. When no card
  fits, the card of that vendor with the most free memory counts the job.

#### Graphics memory of a job

The runner chooses one card for the job. `self.job.card_id` names it. `self.job.loaded()` tells
that the memory is in use:

```python
@job(queue="runner", requirements={"gpu_memory_bytes": 8 * 1024**3, "gpu_vendor": "nvidia"})
async def generate(self, prompt: str) -> None:
    print(self.job.card_id)                    # GPU-b9707215-de05-01cd-b12c-2f32c5455d86
    model = load_model(device=self.job.card_id)
    self.job.loaded()
    async with self.job.finish("succeeded", "done", {"text": model.run(prompt)}):
        pass
```

Until `loaded()`, the runner counts the memory of the job beside the measured use of the card.
Without the call, that memory counts twice for as long as the job runs. `card_id` is `None` on a
node without `Network(capacity=...)` or without a known card. Cards, and work that is not a job:
[Node Network](15-node-network.md).

### Which runner takes a job

On a runner with `Network(capacity=...)`, a routing strategy decides first, then the admission
object. A strategy is a function of `(offer, node)`. It returns a score, or `None` to refuse the
node. The highest score is best.

```text
offer ─▶ my score? ── None ──▶ refuse: skip for a while
             │
             ▼
   another node scores more than 20 % higher?
             ├─ no  ─────────────▶ take: admit, reserve, claim
             └─ yes ─▶ wait 0.5 s, one time ─▶ take
```



| Strategy | Score |
| --- | --- |
| `most_room` (default) | The smaller of the free CPU share and the free memory share. For a job with `gpu_memory_bytes`, also the free share of the best card that fits |
| `first_free` | The same for each node: each runner takes what it is offered |
| `calm_only` | `most_room`, and only a calm node takes the job |
| `origin_first` | The origin of the job when it can run it, else `most_room` |



```python
from stackemic.mesh import JobOffer, NodeView, most_room

def plugged_in(offer: JobOffer, node: NodeView) -> float | None:
    if node.resources.on_battery:
        return None
    return most_room(offer, node)

@job(queue="runner", routing=plugged_in)     # for one operation
async def render(self, run_id: str) -> None: ...

Network(..., capacity=NodeCapacity(), routing=plugged_in)   # for the application
```

- The runner decides from the member records that it holds. A wrong or old value costs at most
  one wait of 0.5 seconds. It never blocks a job and never gives a permission: the claim keeps
  its checks.
- The wait ends early when the better node publishes that it has less room.
- A job with the queue `node:<node-id>` is taken without a strategy.
- A strategy that raises, or returns no finite number, refuses the node. Stackemic logs the error.
- `routing` needs `Network(capacity=...)`. The values of `node.resources`:
  [Node Network](15-node-network.md).

### Order, move, and offer a job again

**Priority.** An origin offers jobs in creation order. `priority_seconds=120` gives a job the
place of one created 120 seconds earlier; a negative value gives a later place. The range is
`-86400` to `86400`, so no job waits for ever. The order applies inside one origin, and a
runner takes turns between origins.

**Move.** `move()` changes a queued job, and arguments that you leave out keep their value:

```python
result = self.jobs.move(
    job_id,
    queue=f"node:{idle_runner}",
    # also optional: payload=, requirements=, priority_seconds=,
    # placement_timeout_seconds= (a new deadline from now)
)
if result is not None and not result.moved:
    ...  # a runner claimed the job, or the job ended: nothing changed
```

A queued job, also one after a lost claim, returns `JobMove(moved=True, status=...)` (its new runners are told). A
claimed, running, or ended job returns `moved=False`, with no change and no cancel request. An
unknown job returns `None`.

The move commits or rolls back with the request or job boundary; in async code, use
`await self.jobs.amove(...)`. The job keeps its ID, creation time, and attempts, and its key
stays bound to the first payload.

A runner with an older offer gets `release(offer, "not_claimed")`. The queue `"local"` or a
local job raises `ValueError`, a payload that does not fit `TypeError`, and a tenant scope
`PermissionError`.

### Choose which jobs a runner takes

`Network(admission=...)` asks your object about each offer. This class admits jobs while a
slot is free:

```python
from stackemic.mesh import JobOffer, ReleaseOutcome

class Slots:
    def __init__(self, free: int) -> None:
        self.free = free

    def admit(self, offer: JobOffer) -> bool:
        if self.free == 0:
            return False
        self.free -= 1
        return True

    def release(self, offer: JobOffer, outcome: ReleaseOutcome) -> None:
        self.free += 1  # not_claimed, succeeded, failed, cancelled, or lost
```

Pass it as `Network(..., admission=Slots(2))`. A `JobOffer` has `origin_node`, `dispatch_id`,
`operation`, `queue`, `requirements`, `created_at`, `priority_seconds`, and `revision`, and no
payload.



| Event | Behavior |
| --- | --- |
| `admit` returns `False` or raises | The job is skipped for 2 s, doubling to 60 s |
| An admitted job ends, a refused job moves, or `admission_changed()` | The wait ends early |
| `admit` accepted an offer | `release` runs exactly once; its errors are only logged |
| `not_claimed`, `lost` | Another runner was first or the job moved; the origin dropped the claim or the node stops |



A runner pulls one job at a time, when no local job waits and a slot is free; refused jobs do
not block later offers. Call `self.network.jobs.admission_changed()` when load drops for a
reason that Stackemic cannot see. It is safe from any thread.

## Configure the worker

```python
jobs = JobsConfig(max_concurrent_jobs=8, lease_seconds=120, attempt_timeout_seconds=600)
```



| `JobsConfig` field | Default | Effect |
| --- | --- | --- |
| `max_concurrent_jobs` | `4` | Handlers that run at the same time, at least 1 |
| `max_attempts` | `3` | Attempts for each job, at least 1 |
| `retry_delay_seconds` | `1.0` | Delay before attempt 2; doubles after that |
| `attempt_timeout_seconds` | `None` | Time limit of one attempt |
| `lease_seconds` | `60.0` | How long a claim lasts without renewal |
| `heartbeat_interval_seconds` | `None` | Renewal interval; `None` is one third of the lease, which is also the maximum |
| `cancellation_grace_seconds` | `5.0` | Time a handler has to end after a cancel or at a stop |
| `poll_interval_seconds` | `0.1` | Wait of an idle worker before it looks again |
| `checkpoint_payload_max_bytes` | `65536` | Size limit of a checkpoint or result payload, at least 2 |
| `finished_retention_seconds` | `604800` (7 days) | Lifetime of finished jobs; `0` keeps them |
| `sqlite_busy_timeout_seconds` | `0.05` | SQLite wait of one job store write |
| `contention_backoff_initial_seconds` | `0.01` | First backoff on a busy database |
| `contention_backoff_max_seconds` | `1.0` | Longest backoff; at least the initial one |



A value out of range raises `ValueError` when `JobsConfig` is built.

### Size the connection pool

Size `pool_size` plus `max_overflow` for your requests, plus two for the job runtime. Each
open `self.job.read()` body and each running `raise_if_cancelled()` call takes one more. Job
writes of one process take turns, so keep boundary bodies short.

On SQLite `BUSY` or `LOCKED`, or a pool checkout timeout, the runtime backs off and retries
while the lease allows. Another claim error is logged and retried. An attempt that cannot
record its end frees its slot, and the lease returns the job.

## Keep the lease

The worker and each checkpoint renew the lease of a running job. A handler without a timely
renewal is cancelled before another worker can claim the job.

| Seconds since the last renewal (defaults) | What happens |
| --- | --- |
| 20 | The next renewal starts |
| 40 | A later arrival logs a warning |
| 55 | The worker cancels the handler |
| 60 | The lease expires; another process can claim the job |

The stop margin, here 5 s, is the smaller of `cancellation_grace_seconds` and the heartbeat
interval. The attempt ends with `JobLeaseLost`, and its later writes are refused.

A blocked loop, a long boundary body, or slow job writes delay a renewal. `stackemic.runtime.jobs.runtime` logs a warning.

One process never runs two attempts of one job. So a handler that ignores its cancellation
blocks the job in its process.

## Rename a job method

A job is identified by the import path of its method, `module.ClassName:method`; the first
example has `export.Runs:export`. Renaming the module, class, or method changes it:



| Job with the old name | Result after the deployment |
| --- | --- |
| Queued local job | Ends `failed` at its next claim, with no retry: `LookupError("Mounted job operation no longer exists: ...")` |
| Queued routed job | Waits for a runner that mounts the name, or ends `Unplaceable` |
| Schedule | A new schedule: it runs at the next due time |



To rename safely, keep the parameters and:

1. Stop enqueueing the old name. Wait until `_stackemic_jobs` has no `pending`, `retry`, or
   `running` row for it, and `_stackemic_job_dispatch` no `queued` or `claimed` row.
2. Deploy the new name. In a network, upgrade runners first, and keep one runner with the old
   name until every origin is drained.

If the queue cannot drain, stop, back up the database, and change `operation` in the `pending`
and `retry` rows of `_stackemic_jobs` and the `queued` rows of `_stackemic_job_dispatch`.

## Watch and stop the job runtime

Stopping the application, or `await api.jobs.stop()`, gives running handlers
`cancellation_grace_seconds`, then cancels them. An interrupted attempt counts: the job goes
to `retry`, or to `failed` on its last attempt, with
`Worker shutdown interrupted the attempt.`

The runtime itself fails only when its claimer task ends with an error, or an attempt with one that is not an `Exception`. It cannot restart in the same process; other running jobs return to the queue
when their lease expires:



| Where | What you see |
| --- | --- |
| Log | An `ERROR` with traceback: `Durable-job runtime <worker id> failed: no job runs in this process any more.` |
| Readiness | `/_stackemic/ready` returns `503` with code `job_runtime_failed` |
| Installed application runtime | The generation stops with reason `job_runtime_failed`; the next client call starts a new one |



Outside a request, `api.jobs` has `get()`, `cancel()`, `move()`, and `await stop()`.
`api.jobs.add_failure_hook(hook)` calls `hook(error)` on failure and returns a remover.
`api.jobs.failure` is that error, or `None`.

`state` is `new`, `starting`, `running`, `stopping`, `stopped`, or `failed`, also in the
readiness payload. States only move forward: one application object runs jobs in one lifespan.

## Retention of finished jobs

A sweep deletes each finished job, its attempts, and its checkpoints after
`finished_retention_seconds` (`0` keeps every job).

The sweep keeps unfinished jobs, and finished jobs that a runner has not yet reported. On an origin, it also deletes the dispatch row.

After a delete, `jobs.get()` returns `None`, and an enqueue with the same key starts a new
job. Keep jobs longer than a caller can retry an enqueue.

- The sweep runs on each node, a tenth of the retention time apart: once a second to once an
  hour, at most 200 jobs per transaction.
- SQLite reuses freed space. To shrink the file, stop the application and run `VACUUM`.

## Create the job tables

The framework revisions of Stackemic create the job tables in every database, also without
`jobs=`. Your application revisions do not describe them.

```bash
alembic upgrade heads                        # creates and upgrades the job tables
stackemic migrate upgrade --app module:api   # production: with a backup and a fence
```

In verify mode, a database that is behind the revision files blocks startup with `schema_not_ready`, and the
message names the commands to run ([Schema Lifecycle](../09-operate/05-schema-lifecycle.md)).

## Fix a job error

Other job errors name their own fix. These need more:



| You see | Why | Do this |
| --- | --- | --- |
| `jobs.enqueue() inside a durable job must run inside a boundary`, `jobs.enqueue() ran in self.job.read() ...` | Between boundaries, or in a read | Move it into a checkpoint or finish |
| `... ran in a replayed boundary ...` | The boundary had already committed | Guard with `if checkpoint.apply:` |
| `jobs.enqueue(queue=...) cannot route ...` | The operation has no network queue | Declare one on the origin and the runners |
| `Scheduled durable jobs require eager durable jobs.`, `Routed durable jobs and runner queues require eager durable jobs.` | A schedule or `Network(queues=...)` with `autostart="jobs"` | Remove the `autostart` |
| `JobLeaseLost` | The lease expired | Shorten boundaries; do not block the loop |
| `Dormant durable jobs require autostart='jobs' on the enqueueing endpoint.` | The worker is dormant | Add `autostart="jobs"` to the endpoint |



Do not combine `autostart="jobs"` with `network=`.

When a job stays `pending` with no error:



| Cause | Do this |
| --- | --- |
| A CLI command enqueued it, or the worker is dormant | [Start the worker](#where-you-can-enqueue) |
| The same app object started a second time | Build a new application object |
| `max_running` or `max_concurrent_jobs` is reached | Wait for a running job to end |
| No runner can take the routed job | Check `queues`, `labels`, permissions, and the mounted operation |



## Next steps

- [Node Network](15-node-network.md) to connect the nodes that run jobs.
- [Migrations and Recovery](../09-operate/04-migrations-and-recovery.md),
  [Production](../09-operate/03-production.md): schema changes, readiness, shutdown.
