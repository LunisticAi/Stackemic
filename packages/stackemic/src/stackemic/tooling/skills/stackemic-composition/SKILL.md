---
name: stackemic-composition
description: Compose static resources and cross-resource workflows with explicit table, transaction, and lifecycle ownership.
---

<!-- docsdoc:managed-skill -->

<!-- docsdoc:skill-dependencies {"references":["stackemic-app-architecture","stackemic-dynamic-stacks","stackemic-integrations"],"skill":"stackemic-composition","version":1} -->

# Stackemic Composition

## Overview

A hybrid stack puts several `BaseModel` classes in one `Stack(...)`. Use it when one workflow reads or
changes several tables in one transaction, and each model is a resource of its own. For rows that live
only with one model, use a Constellation ([Constellations](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/05-composition/04-constellations.md)).

## Workflow

1. Give every table one model with its own `__tablename__`.
2. Pass the primary model first: `Stack(User, Course)`.
3. Subclass the result for endpoints that use both models. Register that class.
4. Never put a `Stack(...)` class inside another `Stack(...)`: routes of its models are lost.

For other needs, use an Orbit for a lifecycle without tables
([Orbits](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/05-composition/05-orbits.md)), or a child application for a separate identity
([Application Composition](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/05-composition/06-application-composition.md)).

In an endpoint, call a model endpoint as `User.register(self, name=name)`. It joins the transaction of the
caller: its `Session.commit()` only flushes, and an error undoes all writes. Its route policies are **not**
checked, so protect the calling endpoint.

Register only the stack class. The application schema then holds the table of the stack class and the table of each model that it composes:

| Stack class | Tables in the application schema |
| --- | --- |
| `ProjectAPI(Stack(User, Project))` | `users`, `projects` |
| `Order(Stack(BaseModel, OrderLine))` with `__tablename__ = "orders"` | `orders`, `order_lines` |
| `Document(Stack(BaseModel, Chunk))` with its own table, where `Chunk` is a `VectorModel` | the table of `Document` only |

`alembic revision --autogenerate` compares this list with the database. With `Network(scope="network")`, each of these tables replicates. Set `__network__ = "local"` on a model to keep its rows on one node.

## Checks

To check the rollback over HTTP, send the same course title twice with two user names. The second call
answers `409`, and the counts stay the same.



| You see | Why | Do this |
| --- | --- | --- |
| `requires an active endpoint context` | A model endpoint is called outside a request | Use `api.stack(...)` |
| `namespace alias 'course' already exists` | The primary has that name | Set `__namespace__` or `namespace_collision_policy` |
| `Duplicate route transport: POST /...` | Two endpoints have one method and path | Change one path or `__route__` |
| `FIELD_PARAM_TYPE_MISMATCH` | The annotation contradicts the field | Remove or fix it |
| Routes of a model are missing | A `Stack(...)` is inside another | Pass the models |
| Two models fill one table, no error | Same `__tablename__` | Rename one |

## Examples

Save this as `app.py` in a project with Stackemic ([Install Stackemic](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/01-start/01-install.md)):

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

`api.stack(Enrollments).enroll(...)` runs the workflow from Python, inside an application lifespan or a
request test.

## Body

- Tutorial: [Group tasks into projects](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/02-tutorial/05-project-task-hybrid.md)
- Variants of one model: [Stack Inheritance](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/05-composition/02-stack-inheritance.md)
- Companion tables: [Constellations](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/05-composition/04-constellations.md)
- Lifecycle without tables: [Orbits](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/05-composition/05-orbits.md)
- Child applications: [Application Composition](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/05-composition/06-application-composition.md)
- Ownership in a large application: [Advanced App Architecture](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/05-composition/09-app-architecture.md) ([stackemic-app-architecture](../stackemic-app-architecture/SKILL.md))
- Stacks from source data: [Factories and Artefacts](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/05-composition/05-factories.md) ([stackemic-dynamic-stacks](../stackemic-dynamic-stacks/SKILL.md))
- Publish the result: [Publish endpoints through adapters](https://github.com/Lunisticai/Stackemic/blob/v0.3.0/docs/user/03-guides/02-publish-endpoints.md) ([stackemic-integrations](../stackemic-integrations/SKILL.md))
