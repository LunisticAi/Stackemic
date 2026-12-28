# Query helper contracts

Signatures, results, values and errors. Choosing a helper: [Query Helpers](../04-basics/06-query-helpers.md).

## Page one endpoint

```python title="app.py"
from sqlalchemy import select

from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import ValidationError
from stackemic.query import PaginatedResult, cursor_paginate, filter_by, paginate, sort_by
from stackemic.query.sorting import validate_sort_fields
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.tooling.testing.helpers import LifespanTestClient

class Post(Stack(BaseModel)):
    __tablename__ = "posts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(80))
    views: Mapped[int] = mapped_column(Integer)

    @POST(auth=False)
    def add(self, title: str, views: int) -> None:
        Session.add(Post(title=title, views=views))

    @GET(auth=False)
    def search(self, q: str = "", sort: str = "-views", page: int = 1) -> dict:
        if invalid := validate_sort_fields(sort, ["views", "title"]):
            raise ValidationError(f"Cannot sort by {invalid}")
        query = sort_by(filter_by(Session.query(Post), title__icontains=q), sort)
        return paginate(query, page=page, per_page=2).to_dict()

    @GET(auth=False)
    def feed(self, cursor: str | None = None) -> dict:
        statement = select(Post).order_by(Post.views.desc())
        session = Session.require_bound()  # the session of this request
        return cursor_paginate(statement, session=session, cursor=cursor, limit=2).to_dict()

app = Stackemic("blog", stacks=[Post], database=SQLite(":memory:")).app

if __name__ == "__main__":
    with LifespanTestClient(app) as client:
        for title, views in [("Python tips", 90), ("Rust", 60), ("Python typing", 75)]:
            client.post("/posts/add", json={"title": title, "views": views})

        found = client.get("/posts/search", params={"q": "python"}).json()
        print([post["title"] for post in found["items"]], found["pagination"]["total"])

        first = client.get("/posts/feed").json()
        cursor = first["pagination"]["next_cursor"]
        second = client.get("/posts/feed", params={"cursor": cursor}).json()
        print([post["title"] for post in second["items"]], second["pagination"]["has_more"])
        print(client.get("/posts/search", params={"sort": "id"}).json()["detail"]["message"])
```

```bash
python app.py
```

```text
['Python tips', 'Python typing'] 2
['Rust'] False
Cannot sort by ['id']
```

## Find a function



| Import from | Names |
| --- | --- |
| `stackemic.query` | `paginate`, `async_paginate`, `cursor_paginate`, `async_cursor_paginate`, `Pagination`, `PaginatedResult`, `CursorPagination`, `CursorResult`, `filter_by`, `FilterSpec`, `parse_filter_params`, `apply_filters`, `sort_by`, `SortSpec`, `parse_sort_param`, `apply_sorting` |
| `stackemic.query.sorting` | `validate_sort_fields`, `sanitize_sort_param`, `SortDirection`, `NullsPosition` |
| `stackemic.query.filtering` | `FilterGroup`, `FilterOperator`, `apply_filter_group` |



## Read offset pages

```text
paginate(query, *, session=None, page=1, per_page=20, max_per_page=100,
         count_query=None)
```

The query can be a list, a legacy query or a `select(...)` with a synchronous `session=`. `async_paginate` takes the same arguments for a `select(...)` and an `AsyncSession` that you create. Both async helpers need `sqlalchemy[asyncio]` and an async database driver.

A `page` or `per_page` below 1 becomes 1. A larger `per_page` is cut to the maximum. `count_query` replaces the count. `Pagination.from_params(...)` applies the same limits.

`PaginatedResult` has `items`, `total`, `page`, `per_page`, `pages`, `has_next`, `has_prev`, `next_page`, `prev_page` and `to_dict()`.



| You return | Response body |
| --- | --- |
| `result.to_dict()` in `-> dict` | `{"items": [...], "pagination": {...}}` |
| `result` | Flat: `items`, `total`, `page`, `per_page`, `pages`, `has_next`, `has_prev` |



A `-> PaginatedResult` annotation publishes a flat OpenAPI schema, so do not use it with `to_dict()`.

## Read cursor pages

```text
cursor_paginate(query, *, session=None, cursor=None, limit=20, max_limit=1000)
```

A limit outside 1 to `max_limit` raises `ValidationError` with the code `invalid_limit`. So an endpoint that passes the limit of its caller answers with HTTP 422.

`async_cursor_paginate` is the `AsyncSession` form. `CursorResult` has `items`, `next_cursor`, `prev_cursor`, `has_more` and `to_dict()`. A missing page has a `None` cursor.

Pages follow the `ORDER BY`, then the primary key of the model; a list pages by position. A statement that selects several models or columns needs an `ORDER BY` with selected columns. Sort values can be `str`, `int`, `float`, `bool`, `datetime`, `date`, `time`, `Decimal` or `UUID`. 

## Write filter values

`filter_by(query, **filters)` joins filters with AND and binds values as SQL parameters. No suffix means equality.



| Suffix | Value |
| --- | --- |
| `__eq`, `__ne`, `__lt`, `__le`, `__gt`, `__ge` | One value |
| `__in`, `__nin` | A list, one value, or `"60,75"` |
| `__between` | A pair or `"60,80"`. Anything else applies **no filter** |
| `__isnull` | `True`, `"true"`, `"1"`, `"yes"` mean NULL. Other strings mean NOT NULL |
| `__contains`, `__startswith`, `__endswith` | Text (SQLite ignores ASCII case) |
| `__icontains` | Text, ignoring case |



Both `filter_by` and `parse_filter_params(mapping)` skip `None`. To find NULL rows, use `deleted_at__isnull=True`, not `deleted_at=None`.

`apply_filters(query, specs, model=None)` applies `FilterSpec(field, operator, value)` items. For OR, use `apply_filter_group(query, FilterGroup(filters, combine="or"), model=None)`; groups can nest.

## Sort by allowed names

`sort_by(query, sort, model=None)` accepts `"-views,title"`, a list of such names, or `SortSpec` items. `apply_sorting(query, specs, model=None)` accepts `SortSpec` items; `parse_sort_param(text)` builds them. `SortSpec(field, direction, nulls)` takes `direction` `asc` (default) or `desc`, and `nulls` `first`, `last` or `default`.



| Call | Result |
| --- | --- |
| `validate_sort_fields("-views,unknown", ["views", "title"])` | `['unknown']` |
| `sanitize_sort_param("-views,x,title", ["views", "title"], default="-views")` | `'-views,title'`, or the default when no name is left |



## Fix an error



| You see | Why | Do this |
| --- | --- | --- |
| `ValueError: unknown field 'views__gte' for Post` (500) | Not a mapped column, or an unknown suffix | Use `__ge`; allow only known names |
| 422 `invalid_cursor` | Not a cursor, or from another sort | Start again without a cursor |
| 422 `invalid_limit` | `limit` outside 1 to `max_limit` | Send a limit in that range |
| `ValueError: ... cannot page on a NULL value` | A sort column holds NULL | Sort by NOT NULL columns |
| `TypeError: session is required ...` | No `session=` | Pass `Session.require_bound()` |
| `TypeError` from `cursor_paginate` | Sort by an expression or with `nulls=`, an offset, or an async session | Sort by columns, drop the offset, or use `async_cursor_paginate` |



Ready-made list endpoints: [Collection Endpoints](../06-capabilities/02-collection-endpoints.md).
