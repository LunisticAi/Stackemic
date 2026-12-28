# Request contracts

The signature of an endpoint says where each value comes from and what the caller
gets back. Stackemic builds validation, OpenAPI and generated clients from it,
so you declare a payload shape once.

```python title="app.py"
from pydantic import BaseModel as PydanticModel, Field
from stackemic import GET, POST, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient

class Filters(PydanticModel):
    subjects: list[str] = Field(min_length=1)
    limit: int = Field(default=10, ge=1, le=100)

class Search(Stack(BaseModel)):
    @POST("runs/{run_id}", auth=False)  # routes need a signed-in caller by default
    def search_run(self, run_id: str, filters: Filters) -> dict:
        return {"run_id": run_id, "filters": filters.model_dump()}

    @GET("runs/{run_id}", auth=False)
    def preview(self, run_id: str, filters: Filters, ids: list[int] = []) -> dict:
        return {"run_id": run_id, "filters": filters.model_dump(), "ids": ids}

app = Stackemic("search-api", stacks=[Search], database=SQLite(":memory:")).app

with LifespanTestClient(app) as client:
    body = {"filters": {"subjects": ["Alice"]}}
    print(client.post("/search/runs/r1", json=body).json())
    params = {"filters": '{"subjects": ["Alice"]}', "ids": [1, 2]}
    print(client.get("/search/runs/r1", params=params).json())
```

```bash
python app.py
```

```text
{'run_id': 'r1', 'filters': {'subjects': ['Alice'], 'limit': 10}}
{'run_id': 'r1', 'filters': {'subjects': ['Alice'], 'limit': 10}, 'ids': [1, 2]}
```

## Choose where a value comes from

The route and the HTTP method decide. A route starts with the stack name, here
`/search`.



| Parameter | Comes from | Example |
| --- | --- | --- |
| Named in the route | Path | `run_id` in `runs/{run_id}` |
| Other, on `POST`, `PUT`, `PATCH` | JSON body field | `filters` in `search_run` |
| Other, on methods without a body | Query string | `filters`, `ids` in `preview` |
| `UploadFile`, limited by `UploadPolicy` | Multipart upload | [File Uploads](../06-capabilities/03-file-uploads.md) |



A return type of `DownloadFile` sends a file. Each value has one location: a
body field sent in the query string is refused.

## Send objects and lists in the query string

An object (a Pydantic model or a `dict`) is one JSON value. OpenAPI shows it
with `content: application/json`. Do not use a `TypedDict` as the type of a
parameter: the request answers 500.

```text
GET /search/runs/r1?filters={"subjects":["Alice"]}&ids=1&ids=2
```

Clients percent-encode the JSON. A `list[T]`, `tuple[T, ...]`, `set[T]` or
`frozenset[T]` parameter repeats its key, also inside `Annotated[...]` or `| None`.

| Query | `ids` in `preview` |
| --- | --- |
| no `ids` | `[]` (the default) |
| `ids=1` | `[1]` |
| `ids=1&ids=2` | `[1, 2]` |

In a JSON body, send a collection as a JSON array.

The generated TypeScript client and the Python client repeat the key for you. Pass an array:

```ts
import { SearchStack } from "stackemic";

await SearchStack.preview({ run_id: "r1", filters: { subjects: ["Alice"], limit: 10 }, ids: [1, 2] });
```

```mermaid
flowchart LR
  A["ids: [1, 2]"] --> B["?ids=1&ids=2"] --> C["ids == [1, 2]"]
  D["ids: []"] --> E["no ids key"] --> F["the endpoint default"]
```

The query string has no form for an empty collection. An empty array sends no key, so the endpoint
uses its default, and a required parameter returns 422. Declare `[]` as the default when an empty
collection must reach the endpoint. The TypeScript client throws before the request when an item is
an object, an array, or `null`.

## Declare required, optional and nullable values



| You write | The caller |
| --- | --- |
| `name: str` | Must send it |
| `limit: int = 10` | Can omit it |
| `parent_id: str \| None = None` | Can omit it or send `null` (`Optional[str]` is the same) |
| Model field `count: int = Field(ge=1, le=500)` | Must stay in the range |
| `TypedDict` key `NotRequired[T]`, in a model field | Can omit the key |



Put constraints in a Pydantic model, as `Filters` does. `Annotated[...]` on a
plain parameter is **not** checked for a `str`, or for a number or list in a
JSON body.

An endpoint can also return a model class, such as `-> Item | None`: generated
clients get the model type. All rules are in
[Request Coercion](../10-reference/07-request-coercion.md).

## Fix a refused request

Stackemic checks the input before your method runs. The body has
`detail.code`, `detail.message` and, for field errors, `detail.details.errors`.



| You see | Why | Do this |
| --- | --- | --- |
| 422 `request_validation_failed` (`too_short`, `int_parsing`, `json_invalid`) | A value breaks its type or constraint, or query JSON is malformed | Fix the field in `errors[].field`, such as `ids.0` |
| 422 `invalid_json` | The body is not valid JSON | Send a JSON object |
| 422 `missing_required_parameters` | A required value is absent | Send it |
| 422 `request_transport_mismatch` (`wrong_location`) | A value is in the wrong place | Move it to the location in the message |
| 422 `ambiguous_request_inputs` | One name arrives from two places, such as body and query | Send it once |
| 422 `validation_failed`, "Unknown body fields." | The body has a field that the method does not declare | Remove it |
| 422 `validation_failed`, "Unknown query parameters." | Same, in the query string | Remove it |
| 413 `payload_too_large` | The body exceeds `max_body_bytes` (default 1048576) | Raise it on `Stackemic(...)` or on the route |
| 403 `permission_denied`, "Authentication required" | The route is closed. Authentication runs before input errors are reported | Sign in, or set `auth=False` on a public route |



An unsupported request or return annotation fails with an error. Stackemic never
replaces it with `Any` or raw input.

## Call the endpoint from TypeScript

Generated methods take path, query and body values in one object. HTTP options
go in a second argument, so fields named `body`, `headers` or `timeoutMs` stay
ordinary fields.

```ts
import { SearchStack } from "stackemic";

await SearchStack.search_run(
  { run_id: "r1", filters: { subjects: ["Alice"], limit: 10 } },
  { headers: { Authorization: `Bearer ${token}` }, timeoutMs: 1_000 },
);
```

The low-level call keeps the locations apart:
`client.request(endpointId, { pathParams, query, body })`. To set up the client,
see [Generated JavaScript and TypeScript clients](../06-capabilities/10-generated-clients.md).

## Related guides

- [Group tasks into projects](../02-tutorial/05-project-task-hybrid.md) refuses bad input in a full application.
- [Serve and sync client artifacts](../06-capabilities/11-client-artifacts.md) shows the generated contracts.
