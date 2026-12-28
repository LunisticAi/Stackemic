# Hybrid Stacks

A hybrid stack puts several `BaseModel` classes in one `Stack(...)`. Use it when one workflow reads or
changes several tables in one transaction, and each model is a resource of its own. For rows that live
only with one model, use a Constellation ([Constellations](04-constellations.md)).

## Enroll a user in a course in one transaction

1. Give every table one model with its own `__tablename__`.
2. Pass the primary model first: `Stack(User, Course)`.
3. Subclass the result for endpoints that use both models. Register that class.
4. Never put a `Stack(...)` class inside another `Stack(...)`: routes of its models are lost.

For other needs, use an Orbit for a lifecycle without tables
([Orbits](05-orbits.md)), or a child application for a separate identity
([Application Composition](06-application-composition.md)).

In an endpoint, call a model endpoint as `User.register(self, name=name)`. It joins the transaction of the
caller: its `Session.commit()` only flushes, and an error undoes all writes. Its route policies are **not**
checked, so protect the calling endpoint.

Save this as `app.py` in a project with Stackemic ([Install Stackemic](../01-start/01-install.md)):

```python title="app.py"
from stackemic import BaseModel, GET, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.errors import ConflictError
from stackemic.schema import Mapped, String, mapped_column

class User(BaseModel):
    __tablename__ = "users"
    name: str

    @POST
    def register(self, name: str):
        user = User(name=name)
        Session.add(user)
        Session.flush()
        return {"name": user.name}

class Course(BaseModel):
    __tablename__ = "courses"
    title: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)

    @POST
    def open(self, title: str):
        if Session.query(Course).filter(Course.title == title).first():
            raise ConflictError("title taken")
        Session.add(Course(title=title))
        Session.flush()
        return {"title": title}

class Enrollments(Stack(User, Course)):  # User is the primary
    __route__ = "enrollments"

    @POST("enroll")
    def enroll(self, user_name: str, course_title: str):
        user = User.register(self, name=user_name)
        course = Course.open(self, title=course_title)  # a refusal undoes the user
        return {"user": user, "course": course}

    @GET("")
    def counts(self):
        return {"users": Session.query(User).count(), "courses": Session.query(Course).count()}

api = Stackemic(
    "learning-demo",
    stacks=[Enrollments],
    database=SQLite("learning.db"),
    prefix="/api",
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
app = api.app
```

```python title="call.py"
from app import Enrollments, api, app
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(app) as client:
    ada = {"user_name": "Ada", "course_title": "Databases"}
    ok = client.post("/api/enrollments/enroll", json=ada)
    print(ok.status_code, ok.json())
    bad = client.post("/api/enrollments/enroll", json={**ada, "user_name": "Grace"})
    print(bad.status_code, bad.json()["detail"]["message"])
    print(client.get("/api/enrollments").json())
    print(api.stack(Enrollments).enroll(user_name="Alan", course_title="Compilers"))
    for route in api.config.routes:
        print(route.http_method, route.path)
```

`User` and `Course` declare no `id` column, so each row gets a UUID string `id`.

`uv run python call.py` prints these lines between its log lines, on a new database:

```text
201 {'user': {'name': 'Ada'}, 'course': {'title': 'Databases'}}
409 title taken
{'users': 1, 'courses': 1}
{'user': {'name': 'Alan'}, 'course': {'title': 'Compilers'}}
POST /api/users/register
POST /api/courses/open
POST /api/enrollments/enroll
GET /api/enrollments
```

`api.stack(Enrollments).enroll(...)` runs the workflow from Python, inside an application lifespan or a
request test.

The refused course also removed Grace, because both writes share one transaction:

```text
POST /api/enrollments/enroll
└─ Enrollments.enroll
     ├─ User.register    INSERT users    ┐ one transaction:
     └─ Course.open      INSERT courses  ┘ all or nothing
```

To check the rollback over HTTP, send the same course title twice with two user names. The second call
answers `409`, and the counts stay the same.

To serve the application, run `uv run stackemic run app:app`. In `dev` mode, this start builds the tables.
Before you change the models of a database that holds records, read
[Migrations and Recovery](../09-operate/04-migrations-and-recovery.md).

## Reach each model and its routes

`Stack(User, Course)` gives you this:

```text
Stack(User, Course)  ──▶  class Enrollments, __route__ = "enrollments"
  ├─ User    (primary)   /api/users/register        rules of User
  ├─ Course              /api/courses/open          rules of Course
  │                      namespace User.course
  └─ own methods         /api/enrollments/...       rules of Enrollments
```



| From an endpoint, or from Python | Code |
| --- | --- |
| Endpoint, through the model | `Course.open(self, title=title)` |
| Endpoint, through the primary | `User.course.open(title=title)` |
| Outside a request | `api.stack(Enrollments).course.open(title="Logic")` |



The namespace is `__namespace__`, or the class name in snake case. The naming, collision, and reserved-name
rules are those of
[Constellations](04-constellations.md).

`__route__` sets the path of the methods of `Enrollments`. Without it, they use the path and the class
settings of the primary: a `summary` method is `/api/users/summary`.

For `parents=`, `constellations=`, `plugins=`, and the other arguments, see the `Stack` table in
[Stack](../04-basics/00-stacks.md).

## Give the stack its own table

The class over `Stack(...)` can also declare a table. Pass `BaseModel` first when the stack class is the main record and the other models are its parts.

```python title="orders.py"
from stackemic import BaseModel, POST, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.schema import ForeignKey, Mapped, String, mapped_column

class OrderLine(BaseModel):
    __tablename__ = "order_lines"

    order_id: Mapped[str] = mapped_column(String, ForeignKey("orders.id"))
    sku: Mapped[str] = mapped_column(String(40), nullable=False)

class Order(Stack(BaseModel, OrderLine)):
    __tablename__ = "orders"
    __route__ = "orders"

    customer: Mapped[str] = mapped_column(String(120), nullable=False)

    @POST("place")
    def place(self, customer, skus: list[str]):
        order = Order(customer=customer)
        Session.add(order)
        Session.flush()
        for sku in skus:
            Session.add(OrderLine(order_id=order.id, sku=sku))
        Session.flush()
        return {"customer": order.customer, "lines": Session.query(OrderLine).count()}

api = Stackemic(
    "orders-demo",
    stacks=[Order],
    database=SQLite("orders.db"),
    mode="dev",
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
```

```python title="call.py"
from orders import Order, api
from stackemic.tooling.testing.helpers import LifespanTestClient

with LifespanTestClient(api.app):
    print(api.stack(Order).place(customer="Ada", skus=["A1", "B2"]))
```

On a new database, between the log lines:

```text
{'customer': 'Ada', 'lines': 2}
```

Register only the stack class. The application schema then holds the table of the stack class and the table of each model that it composes:

| Stack class | Tables in the application schema |
| --- | --- |
| `ProjectAPI(Stack(User, Project))` | `users`, `projects` |
| `Order(Stack(BaseModel, OrderLine))` with `__tablename__ = "orders"` | `orders`, `order_lines` |
| `Document(Stack(BaseModel, Chunk))` with its own table, where `Chunk` is a `VectorModel` | the table of `Document` only |

`alembic revision --autogenerate` compares this list with the database. With `Network(scope="network")`, each of these tables replicates. Set `__network__ = "local"` on a model to keep its rows on one node.

## Take parameter types from model fields

A parameter without an annotation gets the type of the model field with the same name. Add a column to
`Course`, import `Integer`, and add an endpoint to `Enrollments`:

```python
    seats: Mapped[int] = mapped_column(Integer, default=10)  # in Course
```

```python
    @GET("seats/{seats}")  # in Enrollments
    def by_seats(self, seats):
        return {"seats": seats, "type": type(seats).__name__}
```

```python
print(client.get("/api/enrollments/seats/5").json())  # in call.py
print(client.get("/api/enrollments/seats/many").status_code)
```

```text
{'seats': 5, 'type': 'int'}
422
```

When several models declare one name, the first of these wins: the stack subclass, the primary, the other
models, then Constellations.



| Parameter | Result |
| --- | --- |
| No annotation, name of a field | The field type |
| No annotation, no field with this name | `Any` |
| Annotation that fits the field, also `Optional[...] = None` | Accepted |
| Other annotation, field of the subclass or the primary | `FIELD_PARAM_TYPE_MISMATCH` |
| Other annotation, field of another model or Constellation | Your type; the field is ignored |



So a request body `payload: CreateOwnerRequest` can share a stack with another model that has a JSON
`payload` column. Only the names that an endpoint uses matter.

## Fix a composition error



| You see | Why | Do this |
| --- | --- | --- |
| `requires an active endpoint context` | A model endpoint is called outside a request | Use `api.stack(...)` |
| `namespace alias 'course' already exists` | The primary has that name | Set `__namespace__` or `namespace_collision_policy` |
| `Duplicate route transport: POST /...` | Two endpoints have one method and path | Change one path or `__route__` |
| `FIELD_PARAM_TYPE_MISMATCH` | The annotation contradicts the field | Remove or fix it |
| Routes of a model are missing | A `Stack(...)` is inside another | Pass the models |
| Two models fill one table, no error | Same `__tablename__` | Rename one |



## Related guides

- Tutorial: [Group tasks into projects](../02-tutorial/05-project-task-hybrid.md)
- Variants of one model: [Stack Inheritance](02-stack-inheritance.md)
- Companion tables: [Constellations](04-constellations.md)
- Lifecycle without tables: [Orbits](05-orbits.md)
- Child applications: [Application Composition](06-application-composition.md)
- Ownership in a large application: [Application Architecture](09-app-architecture.md) (`stackemic-app-architecture`)
- Stacks from source data: [Factories and Artefacts](05-factories.md) (`stackemic-dynamic-stacks`)
- Publish the result: [Publish endpoints through adapters](../03-guides/02-publish-endpoints.md) (`stackemic-integrations`)
