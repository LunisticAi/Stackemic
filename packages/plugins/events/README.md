# stackemic-events

Tell other parts of the application that something happened.

A plugin for [Stackemic](https://github.com/LunisticAi/Stackemic#readme) applications.

```bash
uv add stackemic-events
```

```python
from stackemic import Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.events import Events

api = Stackemic(
    "my-app",
    stacks=[Note],
    database=SQLite("app.db"),
    plugins=[Events()],
    mode="dev",
)
```

```python
@api.events.on("document.published")
def notify(payload):
    print(payload["title"])


# In an endpoint:
await self.events.emit("document.published", {"title": title})
```

Events stay in the process and are not stored. Use a durable job when a lost event is a problem.

[Options and a complete example](https://github.com/LunisticAi/Stackemic/blob/main/docs/user/07-plugins/04-events.md)

License: MPL-2.0.
