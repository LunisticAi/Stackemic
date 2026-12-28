# stackemic-telemetry

Measure requests and trace endpoints with OpenTelemetry.

A plugin for [Stackemic](https://github.com/LunisticAi/Stackemic#readme) applications.

```bash
uv add stackemic-telemetry
```

```python
from stackemic import Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.telemetry import Telemetry

api = Stackemic(
    "my-app",
    stacks=[Note],
    database=SQLite("app.db"),
    plugins=[Telemetry(trace_requests=True, metrics_enabled=True)],
    mode="dev",
)
```

Configure an OpenTelemetry provider and an exporter in your application: they choose where the
measurements go. Metrics stay active when request tracing is off.

[Options and a complete example](https://github.com/LunisticAi/Stackemic/blob/main/docs/user/07-plugins/11-telemetry.md)

License: MPL-2.0.
