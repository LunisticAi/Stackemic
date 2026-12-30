# iroh

## Purpose and ownership

`Iroh` connects the nodes of a node network directly to each other, also behind NAT. Use it as `Network(transport=Iroh(...))`. It does not serve HTTP; the network is described in [Node Network](../06-capabilities/15-node-network.md).

```text
┌──────────┐      QUIC, encrypted end to end      ┌──────────┐
│  admin   │◀────────────────────────────────────▶│  runner  │
└────┬─────┘                                      └─────┬────┘
     │          ┌──────────────────────────┐            │
     └─────────▶│  your iroh-relay server  │◀───────────┘
                └──────────────────────────┘
  The relay starts a connection, and carries it only when NAT blocks a path.
```

## Install

```bash
uv add 'stackemic[starlette]' 'stackemic-core[network]' stackemic-iroh
```

`stackemic-core[network]` adds keys and certificates, and `stackemic-iroh` adds this transport. The `iroh` 2.x wheels exist for macOS arm64, Linux x86_64 and aarch64 (glibc and musl), and Windows amd64.

## Configure

This application runs as two nodes on one machine. Each node has its own SQLite file and `key_dir`.

```python title="app.py"
import os

from stackemic import GET, BaseModel, Network, Stack, Stackemic
from stackemic.access import Access
from stackemic.adapters.iroh import Iroh
from stackemic.databases import SQLite

NODE = os.environ.get("FLEET_NODE", "admin")  # "admin" or "worker": one machine, two nodes

class Peers(Stack(BaseModel)):
    @GET
    def peers(self):
        return [
            {"state": node.state, "path": node.path, "rtt_ms": node.rtt_ms}
            for node in self.network.nodes()
            if node.node_id != self.network.node_id
        ]

api = Stackemic(
    "media-runner",
    stacks=[Peers],
    database=SQLite(f"{NODE}.db"),
    access=Access(permissions=("runner",)),
    network=Network(
        transport=Iroh(relays=("http://127.0.0.1:3340",), allow_insecure_relays=True),
        roles=("admin",) if NODE == "admin" else ("runner",),
        key_dir=f"keys-{NODE}",
    ),
    mode="dev",
    schema_management={"mode": "bootstrap"},
    policy_defaults={"auth": {"enabled": False, "required": False}},  # local demo only
)
```

For production, give every node the same `https://` relays, and remove `allow_insecure_relays`:

```python
# Two relays: one relay is a single point of failure.
transport = Iroh(relays=("https://relay-1.example.com", "https://relay-2.example.com"))
```



| Option | Default | Effect |
| --- | --- | --- |
| `relays` | `()` | `https://` URLs of your `iroh-relay` servers. |
| `bind_address` | `None` | Local socket, such as `"0.0.0.0:4433"`. |
| `allow_insecure_relays` | `False` | `True` also accepts `http://` relays. For tests and closed networks only. |
| `name` | `"iroh"` | A label for the transport. |



`Iroh` needs `relays` or `bind_address`. QUIC encrypts peer traffic between the node keys, also through a relay. Relay TLS protects only who talks to whom, when, and how much.

## Connect nodes

One node has the `admin` role and signs the certificates of the others. `--app app:api` names the module and the `Stackemic` object.



| Step | Where | Command | Result |
| --- | --- | --- | --- |
| 1. Run a relay | A reachable host | `iroh-relay` | Nodes can find each other |
| 2. Create the network | Admin, once | `stackemic network init --app app:api` | Network key and admin certificate |
| 3. Start the admin | Admin | `stackemic run app:api --port 8761` | Joins are accepted |
| 4. Invite | Admin | `stackemic network invite --app app:api --roles runner` | One ticket, valid once |
| 5. Join | New node | `stackemic network join --app app:api <ticket>` | A certificate |
| 6. Start or restart | New node | `stackemic run app:api --port 8762` | The node connects |



To try it on one machine, install the relay with `cargo install iroh-relay --version 1.2.0 --locked --features server`. Run `iroh-relay --dev`, which serves `http://127.0.0.1:3340`. Then run steps 2 to 6, with `FLEET_NODE=worker` in front of the commands of steps 5 and 6.

A ticket starts with `stkn1.`. `--ttl` sets its lifetime in seconds, and `--tenant` binds the node to a tenant. A node that already serves as `not_joined` must restart after `join`. Relays in containers, renewal, revocation, backups, and upgrades are in [Operate a Node Network](../09-operate/10-node-network.md).

## Verify

Ask a running node who it is connected to. `app.py` reads `self.network.nodes()`:

```bash
curl -s localhost:8761/peers/peers
```

```json
[{"state":"connected","path":"direct","rtt_ms":0}]
```

A peer with a session has `state` `connected`; the other states are in [Node Network](../06-capabilities/15-node-network.md). `path` is `direct` when hole punching worked, and `relay` when traffic goes through a relay. `rtt_ms` is the round-trip time. Call this endpoint over HTTP or MCP, or from an installed CLI command with `run_in="service"`: live network state exists only in the running service.

Two commands read the stored state, and do not show live connections:

```bash
FLEET_NODE=worker stackemic network status --app app:api    # state, network, certificate expiry
FLEET_NODE=worker stackemic network members --app app:api   # every known node
```

A joined node reports `"state": "joined"`.

## Limits and failure behavior



| You see | Why | Do this |
| --- | --- | --- |
| `Iroh needs at least one relay, or bind_address for local testing` | `Iroh()` has neither. | Pass `relays`. |
| `iroh relay must be an https:// URL: ...` | An `http://` relay. | Use `https://`, or `allow_insecure_relays=True` in a test. |
| `join` fails: `peer_unavailable`, `No addressing information available` | No relay. A ticket from the CLI then holds no address. | Configure a relay. |
| Log: `iroh endpoint reached no relay in time` | No relay answered within 15 seconds. | Check the URLs and the relay. |
| `The node network requires a file-backed SQLite database.` | `database=SQLite(":memory:")`. | Give each node its own file. |
| `nodes() needs network membership` | The node has not joined. | Join, then restart. |
| `The network is already initialised.` | A second `network init`. | Nothing. |
| `network init requires the admin permission in Network(roles=...)` | `init` ran on another node. | Run it on the admin. |
| `PeerUnavailableError` | A connect, read, or write failed. | Check the peer and the relay. |
| `ProtocolError` | A message is above `Network.max_message_bytes`. | Send less, or raise the limit on every node. |



- A node dials only relays in its own list. For a peer address with another relay, or none, it uses its first relay.
- One connection allows 128 open streams. One stream carries one request, route stream, or service stream.
- Without a reachable relay, two nodes behind strict NAT cannot connect.
- Nodes of different releases: see "Upgrade the nodes" in [Operate a Node Network](../09-operate/10-node-network.md).
