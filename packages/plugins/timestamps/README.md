# stackemic-timestamps

Add `created_at` and `updated_at` to models that do not have them.

A plugin for [Stackemic](https://github.com/LunisticAi/Stackemic#readme) applications.

```bash
uv add stackemic-timestamps
```

```python
from stackemic import Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.timestamps import Timestamps

api = Stackemic(
    "my-app",
    stacks=[Note],
    database=SQLite("app.db"),
    plugins=[Timestamps()],
    mode="dev",
)
```

`BaseModel` already has both fields. Use the plugin for other models, or to set your own clock with
`now_func`.

[Options and a complete example](https://github.com/LunisticAi/Stackemic/blob/main/docs/user/07-plugins/12-timestamps.md)

License: MPL-2.0.
