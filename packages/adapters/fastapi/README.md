# FastAPI Adapter

External FastAPI transport package. It is an explicit primary ASGI output;
Starlette remains the default when no adapter list is supplied.

The adapter follows `app.factories.refresh`, and route middlewares and route exception
handlers apply to every endpoint route.

Install it with:

```bash
python -m pip install stackemic-fastapi
```

Use it explicitly:

```python
from stackemic.adapters.fastapi import FastAPIAdapter
```

Package entry point: `stackemic.adapters.fastapi` -> `stackemic.adapters.fastapi.adapter:FastAPIAdapter`

- `adapter.py`: FastAPI adapter entrypoint and build result.
- `projection.py`: route and OpenAPI projection.
- `request.py`: request adaptation.
- `response.py`: response adaptation.
- `runtime/`: FastAPI route registration and application assembly.
- `internal/`: internal operational routes.
