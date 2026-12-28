# Cache

## Purpose and ownership

Reuse the result of an expensive read. Mark each function with `cache.cached`: the plugin alone
caches nothing.

```text
call ─▶ build key ─▶ backend has it? ── yes ─▶ return stored result
                            │
                            no ─▶ run function ─▶ store ─▶ return result
```

## Install

```bash
uv add 'stackemic[starlette]' stackemic-caching
uv add --dev httpx  # for the in-process test client on this page
```

## Configure

Save this application as `app.py`:

```python title="app.py"
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.caching import Cache, InMemoryCache

backend = InMemoryCache(default_ttl=60, max_size=100)
cache = Cache(backend=backend)

class Todo(Stack(BaseModel)):
    __tablename__ = "todos"
    title: str

    @GET("open")
    @cache.cached(ttl=300, tags={"todos"})
    def open_todos(self):
        print("counting rows")  # printed on a miss only
        return {"count": Session.query(Todo).count()}

    @POST("")
    def add(self, title: str):
        Session.add(Todo(title=title))
        return {"added": title}

api = Stackemic(
    "cached-todos",
    stacks=[Todo],
    database=SQLite(":memory:"),
    plugins=[cache],
    mode="dev",  # builds the table at startup
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only: public routes
)
app = api.app
```

Put the route decorator above `cache.cached`.

## Verify

Save `verify.py` beside `app.py`, then run `uv run python verify.py`:

```python title="verify.py"
from app import Todo, api, backend, cache
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:

    def count():
        value = client.get("/todos/open").json()["count"]
        print("count:", value)
        return value

    assert count() == 0  # miss
    assert count() == 0  # hit
    client.post("/todos", json={"title": "Ship"})  # changes the todos table
    assert count() == 1  # miss
    print("entries dropped:", backend.invalidate_tags({"todos"}))
    assert count() == 1  # miss
    cache.disable()
    assert count() == 1  # runs the function
print("cache behavior verified")
```

The output without the log lines:

```text
counting rows
count: 0
count: 0
counting rows
count: 1
entries dropped: 1
counting rows
count: 1
counting rows
count: 1
cache behavior verified
```

## Drop entries when data changes

**Tag an entry with a table name, and a change to that table drops it.** So the `POST` above makes
`open_todos` count again.

- Inserts, updates and deletes count, through the ORM or through `insert_row`, `update_row` and
  `delete_row`.
- Entries drop after the commit, not on a rollback.
- A change from a node network peer drops them too.

Any other tag is dropped only by you:



| Call | Effect |
| --- | --- |
| `backend.invalidate_tags({"reports"})` | Drops the entries with one of these tags. Returns the number |
| `backend.delete(key)` | Drops one entry. Returns `True` if it existed |
| `backend.clear()` or `Todo.clear_cache()` | Drops all entries of the backend |
| `Todo.get_cache_stats()` | `{"enabled": True, "backend": "InMemoryCache", "size": 1, "keys": [...]}` |
| `cache.disable()` / `cache.enable()` | Runs functions without the cache / uses it again |
| `cache.reset()` | Removes the backend and sets `enabled` to `True` |
| `cache.is_enabled()`, `cache.get_backend()` | Tell whether a backend is in use, and return it |



Other backends report no `size` or `keys`. A disabled cache ignores writes: clear the backend
before `enable()`.

## Choose the key and what to store

The default key comes from the function and its arguments, and in a request also from the
application, endpoint, tenant and user. Add to `Todo` to set a
readable key, and to skip empty results:

```python
    @GET("search/{word}")
    @cache.cached(
        key="search:{word}",
        tags={"todos"},
        condition=lambda result: result["found"] > 0,
    )
    def search(self, word: str):
        found = Session.query(Todo).filter(Todo.title.contains(word)).count()
        return {"found": found}
```

```python title="search.py"
from app import api, backend
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app) as client:
    print(client.get("/todos/search/Ship").json(), backend.size())
    client.post("/todos", json={"title": "Ship"})
    print(client.get("/todos/search/Ship").json(), backend.size())
```

```text
{'found': 0} 0
{'found': 1} 1
```

`found: 0` is not stored.



| `cache.cached(...)` option | Default | Effect |
| --- | --- | --- |
| `ttl` | `None` | Lifetime in seconds. `None` uses the backend default |
| `key` | `None` | Template filled from keyword arguments. If a name is missing, the generated key is used |
| `tags` | `None` | Set of names to drop entries together |
| `prefix` | `"stackemic"` | Start of each key |
| `condition` | `None` | Gets the result. A false value means: do not store |
| `cache` | `None` | Only for `cached(...)` from `stackemic.plugins.caching`: the `Cache` to use. Inside a request, the registered one is used |



Put every argument that changes the result in a `key` template. A generated key is
`<prefix>:<module>.<function>:<hash>`, plus `#identity=<hash>` in a request. Template values are
percent-encoded, and a key over 200 characters is shortened.

## Choose a backend

`InMemoryCache` belongs to one server process. `RedisCache` is shared storage:



| Processes | `InMemoryCache` | `RedisCache` |
| --- | --- | --- |
| One server | One cache | One cache |
| One server with worker pools ([Worker pools](../06-capabilities/23-worker-pools.md)) | One cache in the main process. The workers read, write, and invalidate it | One cache |
| Several servers, such as `stackemic run --processes 4` | One cache in each server. A server does not hear about the changes of the others | One cache for all servers |



Use a shared backend when several servers use one database. For Redis, install
`'stackemic-caching[redis]'` and run Redis yourself. In `app.py`, replace `backend`:

```python
import redis
from stackemic.plugins.caching import RedisCache

client = redis.Redis.from_url("redis://localhost:6379/0")
backend = RedisCache(client, namespace="todos")
```



| Constructor | Option | Default | Effect |
| --- | --- | --- | --- |
| `Cache` | `backend` | `None` | Storage. Without it, functions always run |
| `Cache` | `enabled` | `True` | `False` bypasses the backend |
| `Cache` | `invalidate_on_change` | `True` | `False` ignores table changes |
| `InMemoryCache` | `default_ttl` | `None` | Lifetime when the decorator gives none. `None`: no expiry |
| `InMemoryCache` | `max_size` | `None` | Entry limit, least recently used first out |
| `RedisCache` | `namespace` | `"stackemic"` | Separates applications in one Redis |
| `RedisCache` | `max_entry_bytes` | `8388608` | Size limit of one entry |



`RedisCache` has no default lifetime: an entry without `ttl` never expires. It keeps whole seconds,
at least 1. It stores JSON data only. `InMemoryCache` also has `size()`, `keys()` and
`cleanup_expired()`, which returns the number of entries it removed.

Your own backend implements `CacheBackend`. Pass it to `Cache`:

```text
get(key: str) -> CacheEntry | None      delete(key: str) -> bool
set(key: str, entry: CacheEntry)        clear() -> None
invalidate_tags(tags: set[str]) -> int
```

`CacheEntry(value, created_at, ttl=None, tags=set())` also has `expires_at` and `is_expired()`.

Exported key builders:

| Function | Arguments |
| --- | --- |
| `generate_cache_key` | `prefix, func, args, kwargs, key_template=None, *, ownership=None` |
| `generate_request_cache_key` | `path, query_params=None, *, prefix="stackemic", authenticated=False, vary_by=None` |

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| The function runs on each call, with no error | The `Cache` is not in `plugins=[...]`, has no backend, or is disabled | Register it with a backend |
| The request answers `500` when Redis is down | Backend errors are not treated as a miss | Handle it in your own backend |
| `TypeError`: `invalidate_cache() got an unexpected keyword argument 'tags'` | On a `Stack` model, `invalidate_cache()` resets the model configuration, not cached data | Use `backend.invalidate_tags` or `backend.delete` |
| `TypeError` or `ValueError` on a Redis write | Not JSON, non-string key, over 64 levels, too large | Return plain data |
| `ValueError`: `Authenticated request caching requires explicit vary_by principal identity.` | `authenticated=True` without a `principal`, or with an empty `vary_by` value | Pass `vary_by={"principal": ...}` |
| `ValueError`: `Client tenant cache identity override is forbidden` | `vary_by` names another tenant | Omit it |
| `cache_ttl=` on a route caches nothing | It is metadata only | Use `cache.cached` |



`RedisCache` removes an undecodable entry. Do not cache `async def` functions, sessions,
streams or ORM rows. Simultaneous misses all run the function.

Next: [Configure plugin activation and scope](../03-guides/01-plugin-activation.md).
