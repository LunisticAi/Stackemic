# Minimal application

One `Item` stack, one SQLite file, one HTTP adapter, and a typed browser client.

| File | Role |
| --- | --- |
| `src/minimal_app/domains/items/stack.py` | The `items` table and its two endpoints |
| `src/minimal_app/app.py` | `Stackemic(...)` |
| `migrations/versions/` | The schema revisions |
| `frontend/` | A Vite page that calls the generated client |

## Run

```bash
cd examples/minimal_app
uv sync
uv run minimal-app-serve
```

The server listens at `http://127.0.0.1:8000`:

```bash
curl --json '{"name":"Widget"}' http://127.0.0.1:8000/api/items
curl http://127.0.0.1:8000/api/items
```

Stackemic refuses anonymous calls by default. Both endpoints set `auth=False`, because this local
example has no user accounts. Remove it, and the routes answer `403`.

For the browser page, follow [`frontend/README.md`](frontend/README.md).
