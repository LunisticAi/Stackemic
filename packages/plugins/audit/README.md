# stackemic-audit

Record who created, updated, or deleted a record, from the endpoint that does it.

A plugin for [Stackemic](https://github.com/LunisticAi/Stackemic#readme) applications.

```bash
uv add stackemic-audit
```

```python
from stackemic import Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.audit import Audit

api = Stackemic(
    "my-app",
    stacks=[Note],
    database=SQLite("app.db"),
    plugins=[Audit()],
    mode="dev",
)
```

```python
@POST("", audit=True)
def create(self, text):
    note = Note(text=text)
    Session.add(note)
    Session.flush()
    self.audit.log_create(note.id, text=text)
    return note
```

The plugin keeps the entries in memory. Give `api.audit.configure(handler=...)` a function to store
them.

[Options and a complete example](https://github.com/LunisticAi/Stackemic/blob/main/docs/user/07-plugins/01-audit.md)

License: MPL-2.0.
