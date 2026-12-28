# stackemic-soft-delete

Mark a record as deleted, and restore it later.

A plugin for [Stackemic](https://github.com/LunisticAi/Stackemic#readme) applications.

```bash
uv add stackemic-soft-delete
```

```python
from stackemic import Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.soft_delete import SoftDelete

api = Stackemic(
    "my-app",
    stacks=[Note],
    database=SQLite("app.db"),
    plugins=[SoftDelete()],
    mode="dev",
)
```

```python
note.soft_delete()
note.restore()
SoftDelete.filter_active(Session.query(Note)).all()
```

The plugin adds the `deleted_at` field. Your endpoints choose when they hide deleted records.

[Options and a complete example](https://github.com/LunisticAi/Stackemic/blob/main/docs/user/07-plugins/10-soft_delete.md)

License: MPL-2.0.
