# Stackemic iroh Adapter

`iroh` peer transport for Stackemic node networks. It connects nodes directly
by node ID over QUIC with NAT hole punching. Self-hosted `iroh-relay` servers
start connections and carry traffic only when hole punching fails. All traffic
is end-to-end encrypted.

It is configured through `Network(transport=...)`, not as an HTTP or server
adapter.

Install it with `python -m pip install stackemic-iroh`.

Supported platforms are the ones `iroh` publishes wheels for: macOS arm64,
Linux x86_64 and aarch64, and Windows amd64.

```python
from stackemic import GET, BaseModel, Network, Stack, Stackemic
from stackemic.access import Access
from stackemic.adapters.iroh import Iroh
from stackemic.databases import SQLite


class Runner(Stack(BaseModel)):
    @GET("status", permissions=["runner"])
    def status(self):
        return {"ready": True}


api = Stackemic(
    "media-runner",
    stacks=[Runner],
    database=SQLite("runner.db"),
    access=Access(permissions=("runner",)),
    network=Network(
        transport=Iroh(relays=("https://relay-1.example.com", "https://relay-2.example.com")),
        roles=("runner",),
    ),
    mode="dev",
)
```

`Iroh(relays=...)` takes `https://` relay URLs. An empty `relays` tuple is
allowed only with `bind_address`, for direct local testing:

```python
Iroh(relays=(), bind_address="127.0.0.1:0")
```

`allow_insecure_relays=True` also accepts `http://` relay URLs, for tests and
closed networks only. Peer traffic stays end-to-end encrypted either way; relay
TLS protects only the metadata between a node and its relay.

With relays, `bind` waits up to 15 seconds for the home relay, so the address a
node advertises names it. A dial to an address without a relay uses the first
relay of the transport.

The transport reports the selected path of each connection as `"direct"` or
`"relay"`, and the round-trip time, through `NodeView`.
