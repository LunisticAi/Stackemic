# Stackemic Starlette Adapter

Starlette transport adapter for Stackemic applications.

Install it with:

```bash
python -m pip install stackemic-starlette
```

```python
from stackemic.adapters.starlette import StarletteAdapter
```

Register `StarletteAdapter()` in a `Stackemic` application's explicit adapter
list to expose its generated routes through Starlette. Runtime behavior,
policies, transactions, and endpoint invocation remain owned by Stackemic's
shared execution layer.

The adapter follows `app.factories.refresh`.

Project documentation: <https://github.com/LunisticAi/Stackemic/tree/main/docs>
