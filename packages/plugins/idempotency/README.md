# stackemic-idempotency

Durable request replay for Stackemic mutation endpoints.

```python
from stackemic import POST, BaseModel, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.idempotency import Idempotency


class Payment(Stack(BaseModel)):
    @POST(idempotency=True)
    def create(self, amount: int):
        return {"amount": amount}


api = Stackemic(
    "payments",
    stacks=[Payment],
    database=SQLite("payments.db"),
    plugins=[Idempotency()],
    mode="dev",
)
```

Clients send one stable `Idempotency-Key` header for each logical mutation. Stackemic stores
successful response data in the owning application database. Repeated requests with the same
key and payload replay that response. Reusing a key with different request data returns `409`.

Schema creation and verification remain deployment or startup work. Request execution never
runs migrations.
