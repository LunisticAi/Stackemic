# Rate Limiting

Rate limiting caps how often a route accepts calls. You declare the limit on the route, and your limiter
function counts the calls. Stackemic ships no counter: **without a limiter, a declared limit does nothing**,
and the application starts with no warning.

```python title="app.py"
import time
from collections import Counter

from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import RateLimitError

WINDOWS = {"sec": 1, "min": 60, "hour": 3600}
counts = Counter()  # one process only

def limit(spec, request, config):
    allowed, unit = config["limit"].split("/")
    window = WINDOWS[unit]
    key = (config["namespace"]["endpoint_id"], int(time.time()) // window)
    counts[key] += 1
    if counts[key] > int(allowed):
        raise RateLimitError("Try again later", retry_after=window)
    return {"X-RateLimit-Remaining": str(int(allowed) - counts[key])}

class Reports(Stack(BaseModel)):
    @GET(rate_limit="2/hour", auth=False)
    def latest(self):
        return {"report": "weekly"}

api = Stackemic(
    "reports",
    stacks=[Reports],
    database=SQLite(":memory:"),
    rate_limit_policy=limit,
)
```

```python title="call.py"
from app import api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    for _ in range(3):
        reply = client.get("/reports/latest")
        body = reply.json()
        print(reply.status_code, body.get("report") or body["detail"]["code"])
        print("  remaining:", reply.headers.get("x-ratelimit-remaining"),
              " retry-after:", reply.headers.get("retry-after"))
```

```text
200 weekly
  remaining: 1  retry-after: None
200 weekly
  remaining: 0  retry-after: None
429 rate_limited
  remaining: None  retry-after: 3600
```

## Declare a limit



| Where | Write | Applies to |
| --- | --- | --- |
| Endpoint | `@GET(rate_limit="10/min")` | That route |
| WebSocket | `@WEBSOCKET("/ws", policies={"rate_limit": "10/min"})` | Each connection attempt |
| Class | `__rate_limit__ = "60/min"` | Every route of the stack |
| Application | `policy_defaults={"rate_limit": "60/min"}` | Every route |
| Plugin | `RateLimit(default_limit="60/min", limiter=limit)` | The scope of the plugin ([RateLimit](../07-plugins/08-ratelimit.md)) |



To open one route under a shared limit, write `policies={"rate_limit": False}`. `rate_limit=False` on a
decorator is ignored.

**The limit is your own text.** Stackemic does not check its format: `"banana"` starts, and your limiter
receives it unchanged.

## Write the limiter

Pass it as `rate_limit_policy=` or `RateLimit(limiter=...)`. It may be sync or `async def`.



| Part | Content |
| --- | --- |
| `spec` | The route: `spec.id`, `spec.path`, `spec.http_method`, `spec.method_name` |
| `request` | The request; can be `None` for an in-process call |
| `config["limit"]` | The declared string |
| Other `config` keys | `enabled`, and the extra keys of a `rate_limit` mapping |
| `config["namespace"]` | `project_key`, `application_id`, `endpoint_id`, `tenant_id`, `workspace_id`, `principal_id` |
| Return a `dict` or `None` | Allow the call; the dict becomes response headers |
| Raise `RateLimitError` | Answer `429`; `retry_after=<whole seconds>` sends `Retry-After` |



Returning `False` does not refuse a call. A `429` carries no headers from earlier returns, only `Retry-After`.

The limiter runs after auth. A caller that auth refuses is not counted, and neither is input of the wrong
type. In-process calls are counted. The full order is in [Policies](06-request-policies.md).

## Count per user or tenant

Build the key from `config["namespace"]`, never from a header that the client chooses. All anonymous callers share
`principal_id=None`. `tenant_id` and `workspace_id` are `None` when there is none. In `limit`:

```python
    owner = config["namespace"]
    key = (owner["endpoint_id"], owner["principal_id"], int(time.time()) // window)
```

## Share the counter between workers

A `Counter` counts in one process, so four workers allow four times the limit. Use a shared store such as
Redis (`uv add redis`). Redis is a service of your application: this page does not start it. In `app.py`, replace `limit`:

```python
import redis

store = redis.Redis(host="localhost", port=6379)

def limit(spec, request, config):
    allowed, unit = config["limit"].split("/")
    window = WINDOWS[unit]
    owner = config["namespace"]
    key = f"rl:{owner['project_key']}:{owner['endpoint_id']}:{int(time.time()) // window}"
    count, _ = store.pipeline().incr(key).expire(key, window).execute()
    if count > int(allowed):
        raise RateLimitError("Try again later", retry_after=window)
    return {"X-RateLimit-Remaining": str(int(allowed) - count)}
```

## Fix limit problems



| You see | Why | Do this |
| --- | --- | --- |
| Every call passes | No `rate_limit_policy` and no `RateLimit(limiter=...)` | Add a limiter |
| `429 rate_limited` | The limiter raised `RateLimitError` | Wait for `Retry-After` |
| `500 internal_error` | The limiter raised another error: bad limit string or store down | Parse strictly, and choose what a store outage does |
| `RateLimit(default_limit=...) requires a limiter callable` at startup | A default with no limiter | Pass `limiter=` |



## Next steps

- [Policies](06-request-policies.md): the other policies.
- [Route Resilience](08-route-resilience.md): limit concurrency and duration.
