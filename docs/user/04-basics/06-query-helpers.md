# Query helpers

`stackemic.query` pages, filters and sorts the rows of a list endpoint. You
build the query with `Session.query(Model)` or `select(Model)`, and the helpers
reshape it. Your endpoint keeps the session and the transaction.

```python title="app.py"
from sqlalchemy import select
from stackemic import GET, POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.query import cursor_paginate, filter_by, paginate, sort_by
from stackemic.query.sorting import sanitize_sort_param
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.tooling.testing.helpers import LifespanTestClient

class Article(Stack(BaseModel)):
    __tablename__ = "articles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    views: Mapped[int] = mapped_column(Integer)

    @POST(auth=False)
    def add(self, title: str, views: int) -> None:
        Session.add(Article(title=title, views=views))

    @GET(auth=False)
    def search(self, q: str = "", sort: str = "-views", per_page: int = 20) -> dict:
        query = filter_by(Session.query(Article), title__icontains=q, views__ge=10)
        query = sort_by(query, sanitize_sort_param(sort, ["views", "title"], default="-views"))
        return paginate(query, per_page=per_page).to_dict()

    @GET(auth=False)
    def feed(self, cursor: str | None = None) -> dict:
        statement = select(Article).order_by(Article.views.desc())
        session = Session.require_bound()
        return cursor_paginate(statement, session=session, cursor=cursor, limit=2).to_dict()

api = Stackemic("articles", stacks=[Article], database=SQLite(":memory:"))

with LifespanTestClient(api.app) as client:
    for title, views in [("Python tips", 90), ("Python typing", 75), ("Rust", 60), ("Old", 5)]:
        client.post("/articles/add", json={"title": title, "views": views})

    found = client.get("/articles/search", params={"q": "python", "per_page": 1}).json()
    info = found["pagination"]
    print([a["title"] for a in found["items"]], info["total"], info["pages"])

    first = client.get("/articles/feed").json()
    cursor = first["pagination"]["next_cursor"]
    second = client.get("/articles/feed", params={"cursor": cursor}).json()
    for page in (first, second):
        print([a["title"] for a in page["items"]], page["pagination"]["has_more"])
```

`python app.py` prints:

```text
['Python tips'] 2 2
['Python tips', 'Python typing'] True
['Rust', 'Old'] False
```

Always return `result.to_dict()`. It gives one JSON object with `items` and
`pagination`.

## Choose offset or cursor pages



| | `paginate` | `cursor_paginate` |
| --- | --- | --- |
| The client sends | `page` | The `next_cursor` or `prev_cursor` of a result |
| `pagination` holds | `total`, `page`, `per_page`, `pages`, `has_next`, `has_prev` | `next_cursor`, `prev_cursor`, `has_more` |
| When rows are added between calls | Pages shift | The next page starts after the last row seen |
| Size | `per_page=20`, capped at `max_per_page=100` | `limit=20`, from 1 to `max_limit=1000` |



`cursor_paginate` follows the `ORDER BY` of the statement and adds the primary
key, so rows with equal values are not skipped or repeated:

```text
ORDER BY views DESC  ─▶  ORDER BY views DESC, id DESC
page 1: (90,1) (75,2)     next_cursor = after (75,2)
page 2: (60,3) (5,4)      prev_cursor = before (60,3)
```

Sort by NOT NULL mapped columns. A cursor is valid only for the sort that made
it. Both helpers also take a list, and a `select(...)` needs `session=`.
`count_query=` gives `paginate` a faster count.

## Filter rows

Add a suffix to a field name in `filter_by`. No suffix means equality.



| Suffix | Matches |
| --- | --- |
| `__eq`, `__ne` | Equal, not equal |
| `__lt`, `__le`, `__gt`, `__ge` | Less, less or equal, greater, greater or equal |
| `__in`, `__nin` | In or not in a list, or a comma-separated string |
| `__contains`, `__icontains` | Contains text, case-sensitive or not (SQLite ignores ASCII case in both) |
| `__startswith`, `__endswith` | Starts or ends with text |
| `__isnull` | `True`, `"true"`, `"1"` or `"yes"` for NULL; else not NULL |
| `__between` | A pair or `"50,80"`; any other value applies **no filter** |



`parse_filter_params` reads the same names from a dictionary. It and
`filter_by` skip `None` values, so find NULL rows with `__isnull=True`. For OR
logic, build a `FilterGroup`:

```python title="app.py (add)"
from stackemic.query import apply_filters, parse_filter_params
from stackemic.query.filtering import FilterGroup, FilterOperator, FilterSpec, apply_filter_group
```

```python title="app.py (add to Article)"
    @GET(auth=False)
    def pick(self) -> list:
        either = FilterGroup(
            [
                FilterSpec("views", FilterOperator.GE, 80),
                FilterSpec("title", FilterOperator.EQ, "Rust"),
            ],
            combine="or",
        )
        return [a.title for a in apply_filter_group(Session.query(Article), either)]

    @GET(auth=False)
    def between(self, span: str = "50,80") -> list:
        specs = parse_filter_params({"views__between": span})
        return [a.title for a in apply_filters(Session.query(Article), specs)]
```

```text
GET /articles/pick     ['Python tips', 'Rust']
GET /articles/between  ['Python typing', 'Rust']
```

## Sort rows safely

`sort_by` takes a string such as `"-views,title"`, where `-` means descending.
A caller must not choose any column, so give request values an allowlist:



| Call | Result |
| --- | --- |
| `validate_sort_fields("-views,unknown", ["views", "title"])` | `['unknown']` |
| `sanitize_sort_param("-views,unknown,title", ["views", "title"])` | `'-views,title'`; `default=` when nothing is left |
| `parse_sort_param("-views,title")` | A list of `SortSpec` |
| `apply_sorting(query, [SortSpec("views", "desc", nulls="last")])` | Sorted query with NULLs last |



`sanitize_sort_param` and `validate_sort_fields` are in
`stackemic.query.sorting`. `cursor_paginate` refuses `nulls=`.

## Use an async session

`Session` in an endpoint is synchronous. `async_paginate` and
`async_cursor_paginate` take a `select(...)` and a SQLAlchemy `AsyncSession`
that you create. Install `sqlalchemy[asyncio]` and your async database driver:

```python
result = await async_paginate(select(Article), session=my_async_session, page=1)
page = await async_cursor_paginate(select(Article), session=my_async_session, limit=20)
```

## Fix a failure



| You see | Why | Do this |
| --- | --- | --- |
| 422 `invalid_cursor` | The string is not a cursor, or the sort changed | Start again without a cursor |
| `ValueError: unknown field 'views__gte' for Article` (500) | Unknown suffix or field, or a relationship | Use `__ge`; allowlist request names |
| 422 `invalid_limit` | `limit` is outside 1 to `max_limit` | Send a limit in that range |
| `ValueError: ... cannot page on a NULL value` | A sort column holds NULL | Sort by NOT NULL columns |
| `TypeError: session is required when paginating a Select` | No `session=` | Pass `Session.require_bound()` |
| `TypeError` from `cursor_paginate` | Sort by an expression or with `nulls=`, or an offset | Sort by columns and drop the offset |



## Related guides

- [Query Helper Contracts](../10-reference/06-query-helpers.md): result fields, cursor rules and errors.
- [Collection Endpoints](../06-capabilities/02-collection-endpoints.md): ready-made collection endpoints.
