# Stackemic WebMCP

WebMCP client-surface integration for Stackemic applications.

Install `stackemic-webmcp` with `stackemic` and an HTTP adapter. Install the
browser package with `npm add @lunisticai/stackemic-webmcp`.

Register the adapter in `app.py`, then select browser tools in `webmcp.py`:

```python
# app.py
from stackemic import GET, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.webmcp import WebMCPAdapter
from stackemic.databases import SQLite


class Product(Stack(BaseModel)):
    __tablename__ = "products"
    name: str

    @GET
    def list(self):
        """List the products."""
        return [{"name": product.name} for product in Session.query(Product)]


api = Stackemic(
    "catalog",
    stacks=[Product],
    database=SQLite("catalog.db"),
    adapters=[StarletteAdapter(), WebMCPAdapter()],
    mode="dev",
)
```

```python
# webmcp.py
from app import api

webmcp = api.webmcp.surface("public", endpoints=["Product.list"])
```

The client adapter contributes a versioned WebMCP artifact surface. The browser
registers selected tools with `document.modelContext` and invokes them through
the existing HTTP client. An omitted or empty `endpoints` list exposes no tools.
For an installed application, declare `webmcp.py:webmcp` under
`stackemic.adapter-applications` with the canonical file-export resolver.
Stackemic loads the owning `webmcp.py` automatically before development
startup or `api.sync()` generates client artifacts. Installed runtimes load
only declared adapter exports. Start the backend normally before frontend
project-key sync or Vite build; the frontend reads its generated artifact and
does not run Python artifact generation itself. An app created separately from
the exported `app.py` does not inherit that file's WebMCP surface.
