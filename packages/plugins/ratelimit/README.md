# stackemic-ratelimit

Limit how often a caller can use an endpoint.

A plugin for [Stackemic](https://github.com/LunisticAi/Stackemic#readme) applications.

```bash
uv add stackemic-ratelimit
```

```python
from stackemic import Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.ratelimit import RateLimit

api = Stackemic(
    "my-app",
    stacks=[Note],
    database=SQLite("app.db"),
    plugins=[RateLimit(default_limit="100/min", limiter=limit_requests)],
    mode="dev",
)
```

```python
@GET("latest", rate_limit="10/min")
def latest(self):
    return {"report": "weekly"}
```

You supply `limiter`: the function that counts a request and raises `RateLimitError` to refuse it. The
documentation has a complete example.

[Options and a complete example](https://github.com/LunisticAi/Stackemic/blob/main/docs/user/07-plugins/08-ratelimit.md)

License: MPL-2.0.
