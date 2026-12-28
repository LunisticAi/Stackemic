# Starlette Adapter

External Starlette adapter package.

Use it explicitly:

```python
from stackemic.adapters.starlette import StarletteAdapter
```

- `adapter.py`: Starlette adapter entrypoint and framework guard.
- `app.py`: Starlette app assembly.
- `routes.py`: transport route assembly.
- `request.py`: request adaptation.
- `response.py`: response adaptation.
- `streaming.py`: streaming handler adaptation.
- `websocket.py`: websocket handler entrypoint exports.
- `subsystems.py`: backend capability helpers.
- `internal/`: internal operational routes.
