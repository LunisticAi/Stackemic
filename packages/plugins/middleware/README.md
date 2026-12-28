# stackemic-middleware

Compress large HTTP responses with gzip.

A plugin for [Stackemic](https://github.com/LunisticAi/Stackemic#readme) applications.

```bash
uv add stackemic-middleware
```

```python
from stackemic import Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.middleware import Middleware

api = Stackemic(
    "my-app",
    stacks=[Note],
    database=SQLite("app.db"),
    plugins=[Middleware(compression=True, gzip_minimum_size=500)],
    mode="dev",
)
```

Install the `compression` extra for this option: `uv add "stackemic-middleware[compression]"`.

[Options and a complete example](https://github.com/LunisticAi/Stackemic/blob/main/docs/user/07-plugins/07-middleware.md)

License: MPL-2.0.
