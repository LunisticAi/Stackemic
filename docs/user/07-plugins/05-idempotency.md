# Idempotency

## Purpose and ownership

`Idempotency` makes a retried write safe. The client sends one `Idempotency-Key` per
change. A retry with that key gets the first response, and your method does not run again.

```text
POST + Idempotency-Key
        │  authentication, validation
        ▼
┌──────────────────┐   new key   ┌────────────────────────────┐
│ Key seen before? │────────────▶│ Run method, store response │
└──────────────────┘             └────────────────────────────┘
        │ yes
        ├─ same data, finished ──▶ stored response
        ├─ same data, running  ──▶ 425 idempotency_request_in_progress
        └─ other data          ──▶ 409 idempotency_key_conflict
```

## Install

```bash
uv add 'stackemic[starlette]' stackemic-idempotency
uv add --dev httpx  # for the in-process test client on this page
```

You need a SQL database.

## Configure

Mark each POST, PUT, PATCH, or DELETE route with `idempotency`. No route replays without it.

```python title="app.py"
from stackemic import GET, POST, BaseModel, SchemaManagementConfig, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.idempotency import Idempotency

class Charge(Stack(BaseModel)):
    __tablename__ = "charges"
    amount: int

    @POST("", idempotency={"scope": "application"})  # anonymous callers can use it
    def create(self, amount):
        charge = Charge(amount=amount)
        Session.add(charge)
        Session.flush()
        return {"id": charge.id, "amount": charge.amount}

    @GET("count")
    def count(self):
        return {"count": Session.query(Charge).count()}

api = Stackemic(
    "idempotent-charges",
    stacks=[Charge],
    database=SQLite("idempotency-demo.db"),
    prefix="/api",
    plugins=[Idempotency()],  # only needed to change options
    mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only: public routes
)
app = api.app
```

Send one charge, retry it, then break the two rules. Run `uv run python verify.py`
with no `idempotency-demo.db` file:

```python title="verify.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    def charge(amount, key="charge-1"):
        headers = {"Idempotency-Key": key} if key else {}
        response = client.post("/api/charges", headers=headers, json={"amount": amount})
        replayed = response.headers.get("idempotency-replayed", "false")
        body = response.json()
        print(response.status_code, "replayed=" + replayed,
              body["detail"]["code"] if "detail" in body else body)
        return response

    first = charge(100)
    replay = charge(100)  # the retry of a lost response
    conflict = charge(200)  # same key, other data
    missing = charge(100, key=None)
    count = client.get("/api/charges/count").json()
    assert first.status_code == replay.status_code == 201
    assert first.json() == replay.json()
    assert conflict.status_code == 409 and missing.status_code == 400
    assert count == {"count": 1}
print("verified:", count)
```

The output, without the server logs:

```text
201 replayed=false {'id': 'a66217c3-31ea-4164-9a05-5df70da0c64c', 'amount': 100}
201 replayed=true {'id': 'a66217c3-31ea-4164-9a05-5df70da0c64c', 'amount': 100}
409 replayed=false idempotency_key_conflict
400 replayed=false idempotency_key_required
verified: {'count': 1}
```

A replay has the stored status and body, plus the headers `Idempotency-Replayed: true`
and `Idempotency-Key`.

### Choose who the key belongs to

The scope names the verified identity that a caller must have. A principal is the signed-in caller. **The two forms of the
argument have different default scopes.**



| On the route | Scope | Anonymous caller |
| --- | --- | --- |
| `idempotency=True` | `principal` | `400 idempotency_identity_missing` |
| A mapping without `scope` | `application` | Accepted |
| `{"scope": "application"}` or `{"scope": "root"}` | As written | Accepted |
| `{"scope": "principal"}`, `"tenant"`, or `"workspace"` | As written | Needs that identity |



In every scope, a key is separate per project, application, endpoint, tenant, workspace,
and principal. Two users who send `charge-1` do not share a response.

### Set the key lifetime



| `Idempotency(...)` | Route mapping | Default | Effect |
| --- | --- | --- | --- |
| `ttl_seconds` | `ttl_seconds` | `86400.0` (24 hours) | How long a key is kept. After that, it runs the method again |
| `lease_seconds` | `lease_seconds` | `30.0` | How long a running request holds its key. Set it longer than your slowest run |
| `max_response_bytes` | none | `1048576` | Largest stored JSON body plus stored headers. A positive integer |
| none | `scope` | See above | `root`, `application`, `tenant`, `workspace`, or `principal` |
| none | `enabled` | `True` | `False` turns replay off for the route |



The two durations must be positive finite numbers. A route writes them like this:
`idempotency={"scope": "application", "ttl_seconds": 3600, "lease_seconds": 60}`.

### Request fingerprint

Two requests are the same when the method, the caller, and the validated parameters are
equal. The raw body does not count. Add to `app.py`:

```python
# at the top: from datetime import datetime
#             from pydantic import BaseModel as Schema
class Part(Schema):  # above Charge
    sku: str
    quantity: int = 1

# in Charge, indented as a method:
@POST("split", idempotency={"scope": "application"})
def split(self, parts: list[Part], due: datetime):
    return {"parts": len(parts), "due": due}
```

```python
# in verify.py, inside the `with` block
def split(parts, due):
    response = client.post("/api/charges/split", headers={"Idempotency-Key": "split-1"},
                           json={"parts": parts, "due": due})
    print(response.status_code, response.headers.get("idempotency-replayed", "false"))

split([{"sku": "a"}], "2026-12-21T00:00:00Z")
split([{"sku": "a", "quantity": 1}], "2026-12-21T00:00:00+00:00")  # same values
split([{"sku": "b"}], "2026-12-21T00:00:00Z")
```

```text
201 false
201 true
409 false
```

The order of the items in a `set` parameter does not matter. Default values are part of
the fingerprint: if a release changes one, a retry with an older key can get `409`.

### Keys from MCP and the CLI

The replay rules are the same for each interface. Only the place of the key differs.



| Interface | Send the key as | Without a key |
| --- | --- | --- |
| HTTP | `Idempotency-Key` header | `400 idempotency_key_required` |
| MCP tool | `idempotency_key` argument | Tool error `idempotency_key_required` |
| CLI command | `--idempotency-key` option | A new key for each run |



See [FastMCP](../08-adapters/03-fastmcp.md), section "Idempotent endpoints", and
[Typer](../08-adapters/04-typer.md), section "Idempotent commands". For generated
clients, which can make the key and retry a write, see
[Configure client requests and deployment](../03-guides/05-client-requests.md) (TypeScript) and
[Python Client](../06-capabilities/12-python-client.md) (Python).

## Verify

In development, `bootstrap` creates the plugin table `stackemic_request_idempotency`.
For production, put it in a revision with your models:

```bash
uv run stackemic migrate init --app app:api
uv run alembic upgrade heads
uv run alembic revision --autogenerate -m "initial schema"
uv run alembic upgrade heads
```

The revision step reports the table without extra setup:

```text
Detected added table 'charges'
Detected added table 'stackemic_request_idempotency'
```

The table exists only when a route declares `idempotency`. To build migration metadata
yourself, `idempotency_schema_metadata()` returns a SQLAlchemy `MetaData` with the table.
See [Schema Management Reference](../10-reference/11-schema-management.md).

## Limits and failure behavior

The key is saved first. The response is then saved in the transaction of your method.

```text
reserve key       own commit, before the method
run the method ─┐ one transaction: both commit, or both
store response ─┘ roll back and the key is released
```

So a failed request can be retried with the same key. `Session.commit()` in an idempotent
method is refused, because the runtime owns that commit.



| You see | Why | Do this |
| --- | --- | --- |
| `400 idempotency_key_required` | No key | Send one |
| `400 idempotency_key_too_long` | Key over 255 characters | Use a UUID |
| `400 idempotency_identity_missing` | The scope needs an identity the caller lacks | Sign in, or use `application` |
| `409 idempotency_key_conflict` | Same key, other data | Use a new key for a new change |
| `422 request_payload_not_canonical` | A value has no JSON form, such as `NaN` | Fix the value |
| `425 idempotency_request_in_progress` | The first request still runs | Retry after `Retry-After: 1` |
| `500 explicit_commit_refused` | The method calls `Session.commit()` | Remove the call |
| `500 idempotency_response_too_large` | Over `max_response_bytes`. The change rolls back | Return less, or raise the limit |
| `500 idempotency_response_unavailable` | The response is not JSON. The change rolls back | Return JSON data |
| `503 idempotency_backend_unavailable` | Plugin disabled, no database, bad duration, or the key was taken over | Read the message |
| `ValueError: idempotency is supported only on mutation endpoints` | On a `GET` route | Remove it |
| `ValueError: idempotency is not supported on stream endpoints` | On a `@STREAM` route | Remove it |
| `ValueError: ... returns DownloadFile and cannot use idempotency.` | On a download route | Remove it |



Know these boundaries:

- A replay sends the same JSON for models, dataclasses, rows, and dates. It keeps only
  these headers: content type, ETag, location, cache control, and request ID.
- After the lease ends, a retry can take over a request that is still running.
- A rollback cannot undo a payment or an email. This is not exactly-once delivery to
  external systems, so make those calls safe to repeat.
- The plugin does not delete expired rows. A row is reused when its key comes back.
- On a node network, a peer call forwards `Idempotency-Key`. Each node has its own table,
  so send the retries of one change to the same node.
