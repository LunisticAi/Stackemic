# stackemic-logging

Log each HTTP request with its route, status, duration, and request ID.

A plugin for [Stackemic](https://github.com/LunisticAi/Stackemic#readme) applications.

```bash
uv add stackemic-logging
```

```python
from stackemic import Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.logging import Logging

api = Stackemic(
    "my-app",
    stacks=[Note],
    database=SQLite("app.db"),
    plugins=[Logging(log_request_start=True)],
    mode="dev",
)
```

The response returns the `X-Request-ID` header, so a caller can find its request in the log.

[Options and a complete example](https://github.com/LunisticAi/Stackemic/blob/main/docs/user/07-plugins/06-logging.md)

License: MPL-2.0.
