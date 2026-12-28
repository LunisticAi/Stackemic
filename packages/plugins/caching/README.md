# stackemic-caching

Reuse the result of an expensive, bounded read instead of computing it for every call.

```bash
python -m pip install stackemic stackemic-caching
```

For Redis, install `stackemic-caching[redis]` and pass a `RedisCache` with your own client.

```python
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.caching import Cache, InMemoryCache

cache = Cache(backend=InMemoryCache(default_ttl=60, max_size=100))


class Reports(Stack(BaseModel)):
    @GET("weekly")
    @cache.cached(ttl=60, tags={"reports"})
    def weekly(self):
        return {"total": 42}


api = Stackemic(
    "reports",
    stacks=[Reports],
    database=SQLite(":memory:"),
    prefix="/api",
    plugins=[cache],
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
app = api.app
```

A tag that is the name of a table drops the entry when that table changes.

See [Cache](https://github.com/Lunisticai/Stackemic/blob/main/docs/user/07-plugins/03-caching.md) for the options, the invalidation rules, and
the failure behavior.
