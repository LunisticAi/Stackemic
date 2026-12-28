# RateLimit

## Purpose and ownership

`RateLimit` gives your routes a default limit, such as two calls per minute, and connects it to your counter.
A call over the limit gets `429`. The plugin counts nothing itself: you write the limiter function.

```text
call ──▶ limiter(spec, request, config) ──┬─ returns ───────────────▶ endpoint
                                          └─ raises RateLimitError ─▶ 429
```

## Install

```bash
uv add 'stackemic[starlette]'  # includes stackemic-ratelimit
uv add --dev httpx  # for the in-process test client on this page
```

## Configure

Every route of this application accepts two calls per minute. The routes are public to keep the example short.

```python title="app.py"
import math
import time
from threading import Lock

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import RateLimitError
from stackemic.plugins.ratelimit import RateLimit

counts = {}  # one process only
lock = Lock()

def limit_requests(spec, request, config):
    allowed, unit = config["limit"].split("/")
    window = {"sec": 1, "min": 60, "hour": 3600, "day": 86400}[unit]
    key = config["namespace"]["endpoint_id"]  # one counter for each route
    now = time.monotonic()
    with lock:
        start, used = counts.get(key, (now, 0))
        if now - start >= window:
            start, used = now, 0
        used += 1
        counts[key] = (start, used)
    if used > int(allowed):
        raise RateLimitError("Quota exceeded", retry_after=math.ceil(start + window - now))
    return {"X-RateLimit-Remaining": str(int(allowed) - used)}

class Reports(Stack(BaseModel)):
    @GET("latest")  # gets the default limit
    def latest(self):
        return {"report": "weekly"}

api = Stackemic(
    "limited-reports",
    stacks=[Reports],
    database=SQLite(":memory:"),
    prefix="/api",
    plugins=[RateLimit(default_limit="2/min", limiter=limit_requests)],
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only: public routes
)
app = api.app
```



| `RateLimit` argument | Default | Effect |
| --- | --- | --- |
| `default_limit: str` | `None` | The limit of each route in the plugin's scope that declares none. Needs `limiter`. |
| `limiter` | `None` | Your counter. Alone, it serves only the limits that routes declare. |



Both arguments are keyword-only. `RateLimit()` with neither counts nothing.

## Verify

Call the route three times:

```python title="verify.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    replies = [client.get("/api/reports/latest") for _ in range(3)]

for reply in replies:
    left = reply.headers.get("x-ratelimit-remaining")
    print(reply.status_code, "remaining:", left, "retry-after:", reply.headers.get("retry-after"))
print(replies[-1].json()["detail"]["code"], "-", replies[-1].json()["detail"]["message"])

assert [reply.status_code for reply in replies] == [200, 200, 429]
assert replies[0].headers["x-ratelimit-remaining"] == "1"
assert int(replies[-1].headers["retry-after"]) > 0
print("rate limit verified")
```

```bash
uv run python verify.py
```

The output, without the log lines:

```text
200 remaining: 1 retry-after: None
200 remaining: 0 retry-after: None
429 remaining: None retry-after: 60
rate_limited - Quota exceeded
rate limit verified
```

## Change the limit of one route

A route or a class can declare its own limit. It replaces the default. In `Reports`:

```python
    __rate_limit__ = "60/min"  # the routes of this class

    @GET("export", rate_limit="1/hour")  # this route
    def export(self):
        return {"report": "full"}

    @GET("health", policies={"rate_limit": False})  # no limit
    def health(self):
        return {"ok": True}
```

To open a route, write `policies={"rate_limit": False}`. The decorator argument `rate_limit=False` is
ignored, and the limiter still counts the route.

## Write the limiter

The limiter is a `def` or `async def` function with three arguments.



| Part | Content |
| --- | --- |
| `spec` | The route: `spec.id`, `spec.path`, `spec.http_method`, `spec.method_name` |
| `request` | The request. It can be `None` for an in-process call. |
| `config["limit"]` | The declared string, unchanged |
| `config["enabled"]` | `True` |
| `config["namespace"]` | A dict of the six keys below. Build the counter key from it. |
| Other keys of `config` | The extra keys of `policies={"rate_limit": {"limit": "9/min", "cost": 3}}` |
| Return `None` or a dict | Allow the call. The dict becomes response headers. |
| Raise `RateLimitError` | Answer `429`. `retry_after=<whole seconds>` sends `Retry-After`. |



The keys of `config["namespace"]` are `project_key`, `application_id`, `endpoint_id`, `tenant_id`,
`workspace_id`, and `principal_id`. To give each signed-in caller a separate quota, add the caller to the key
in `limit_requests`:

```python
    owner = config["namespace"]  # principal_id is the verified user, or None
    key = (owner["endpoint_id"], owner["principal_id"])
```

Never build the key from a header that the client chooses, such as `X-Role`.

Without the plugin, pass the same function as `Stackemic(rate_limit_policy=limit_requests)`. The
[Rate Limiting](../06-capabilities/07-rate-limiting.md) page has a Redis limiter that several workers share.

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| Startup fails: `RateLimit(default_limit=...) requires a limiter callable` | A default with no limiter | Pass `limiter=` |
| A declared limit does nothing, with no warning | No `limiter=` and no `rate_limit_policy=` | Add a limiter |
| A wrong string such as `"banana"` starts | Stackemic does not check the format | Parse it strictly in the limiter |
| `500 internal_error` | The limiter raised another error, such as a bad string or a store that is down | Choose what a store outage does. Do not allow the call for a security quota. |
| `return False` does not refuse | Only an exception refuses | Raise `RateLimitError` |
| Four workers allow four times the limit | A counter in memory belongs to one process | Use an atomic shared store |



A `429` carries `Retry-After`, not the headers that earlier calls returned. A rate limit does not limit
concurrent work: see [Route Resilience](../06-capabilities/08-route-resilience.md).

## Next steps

- [Rate Limiting](../06-capabilities/07-rate-limiting.md): declare limits, and share the counter.
- [Policies](../06-capabilities/06-request-policies.md): the order of auth, limits, and validation.
