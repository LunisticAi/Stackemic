# Push

## Purpose and ownership

`stackemic-push` sends phone and browser notifications over a
node network ([Node Network](../06-capabilities/15-node-network.md)). A *full member* holds
the network's data and sends; a device is a *light member* and holds none. Only the device
can read the text (RFC 8291).

Import `stackemic.plugins.push`. `push_network()` returns the `NetworkContribution` of `push_application`. `stackemic_push_registrations` and `stackemic_push_settings` replicate; `stackemic_push_sends` is local. Vectors: `src/vectors/push-vectors.json`.

## How a notification travels

```text
device             full member                 relay      APNs / FCM
  │─ Push.register ─▶│ copies it to all full members
  │       Push.send ▶│ check certificate, encrypt, queue
  │                  │─ POST /v1/push ─────────▶│────────────▶│
  │◀────────────── text that only the device reads ───────────│
```

Web Push needs only `rotate_vapid`.

## Install

```bash
uv add 'stackemic[starlette]' stackemic-push
uv add --dev httpx  # for the in-process test client on this page
```

## Configure

Merge `push_application` (extra options go to `Stackemic`) into an application with
`jobs=` and `network=`:

```python title="app.py"
from stackemic import POST, BaseModel, JobsConfig, SchemaManagementConfig, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.mesh import LocalNetwork, LocalTransport, Network
from stackemic.plugins.push import Push, push_application

BOOTSTRAP = SchemaManagementConfig(mode="bootstrap")

class Chat(Stack(BaseModel)):
    @POST("message")
    def message(self, text: str, message_id: str):
        return Push.send(
            self,
            "all",
            {"text": text},
            collapse_key="chat.42",
            idempotency_key=message_id,
            ttl_seconds=3600,
        )

api = Stackemic(
    "chat",
    stacks=[Chat],
    apps=[push_application(SQLite("push.db"), mode="dev", schema_management=BOOTSTRAP)],
    apps_modes={"push": "merge"},
    database=SQLite("chat.db"),
    jobs=JobsConfig(),
    network=Network(
        transport=LocalTransport(LocalNetwork()),
        roles=("admin",),
    ),
    mode="dev",
    schema_management=BOOTSTRAP,
    policy_defaults={"auth": {"enabled": False, "required": False}},  # demo only: public routes
)
app = api.app

if __name__ == "__main__":
    from stackemic.tooling.testing.helpers import LifespanTestClient

    with LifespanTestClient(api.app) as client:
        body = {"text": "Hi", "message_id": "msg-42"}
        print(client.post("/chat/message", json=body).json())
```

```bash
uv run stackemic network init --app app:api
uv run python app.py
```

```text
{'enqueued': [], 'skipped': []}
```

Both lists are empty because no device is registered yet. A device is another node, so add one next.

### Deploy several nodes

With [iroh](../08-adapters/08-iroh.md), full members must hold data:

```python
access=Access(permissions=("server",)),
network=Network(transport=Iroh(...), roles=("admin",),
                data_permissions=("admin", "server")),
```

```bash
uv run stackemic network invite --app app:api --roles server         # full member
uv run stackemic network invite --app app:api --roles push.register  # device
```

### Register a device

On the device:

```python
await self.network.call(server_id, Push.register, {
    "platform": "apns",  # or "fcm", "webpush"
    "endpoint": device_token,  # webpush: https, 2048 bytes max
    "p256dh": p256dh, "auth": auth,  # receiver keys, base64url
    "label": "Ada's phone",  # optional, 128 max
})  # {"node_id": "<device node ID>", "platform": "apns"}
```

In push, a light member is a member without a data permission. It can be a Python node or a TypeScript light member. A TypeScript one registers through a protocol 9 light session: `member.call(adminId, routeId, { platform, endpoint, p256dh, auth })`.

Devices also call `Push.unregister` and `Push.vapid_key`, all with `push.register`. A new
registration replaces the old one. Tokens have up to 4096 bytes.

In JavaScript:

```ts
import { decryptPushRecord, generatePushKeys, parsePushEnvelope } from "@lunisticai/stackemic/push";
const keys = await generatePushKeys();
const message = parsePushEnvelope(await decryptPushRecord(record, keys));
```

`record` is the field `c` of an APNs or FCM message, or the body of a Web Push event. APNs
shows `New notification` until your notification service extension decrypts `c`.

### Send and read the receipt

`Push.send(self, targets, payload, ...)` takes:

| Argument | Accepted values |
| --- | --- |
| `targets` | `"all"` or a list of node IDs |
| `payload` | JSON value or `bytes` |
| `collapse_key` | `[A-Za-z0-9._-]{1,64}`; platforms can see it, so no private data |
| `idempotency_key` | 1 to 255 characters |
| `ttl_seconds` | required, 0 to 2419200 (28 days) |
| `priority` | `"normal"` (default), `"high"` |

With one registered device, send to `"all"`. Then send again with the same
`idempotency_key` to `["<node ID>", "all-unknown"]`. The two receipts are:

```text
PushReceipt(enqueued=('<node ID>',), skipped=())
PushReceipt(enqueued=(), skipped=(
    PushSkip(node_id='all-unknown', reason='not_registered'),
    PushSkip(node_id='<node ID>', reason='duplicate')))
```

`duplicate` lasts `max(ttl_seconds, 60)` seconds. `not_eligible`: bad, expired, revoked,
superseded, or tenant certificate, or no `push.register`.

## Delivery guarantee

The platform gets it at least once within the TTL; a repeat replaces the first one.
Send each event from one member: they do not share sent keys.
Jobs survive restarts and log `push delivery result=...`:

| Result | Meaning |
| --- | --- |
| `delivered` | accepted |
| `failed` | any other status (`400`, `401`, `413`) or private Web Push address |
| `gone` | `410` (Web Push also `404`); registration deleted |
| `expired` | TTL ends before the next retry |
| `stale`, `not_eligible` | registration or certificate changed |
| `no_transport` | **nothing sent** (no relay or VAPID key), yet the job succeeds |

`429`, `5xx`, and network errors retry after `Retry-After`, else 30 seconds.

## Size limits

`PushPayloadTooLarge` queues nothing:

```text
push payload too large for apns: 5562 bytes, limit 3840
```

| Platform | Limit of the encrypted record | Your JSON, about |
| --- | --- | --- |
| `webpush` | 4096 bytes | 3900 bytes |
| `apns` | 3840 base64url characters | 2700 bytes |
| `fcm` | 4000 base64url characters | 2800 bytes |

## Clear a notification

```python
Push.clear(self, "all", collapse_key="chat.42", idempotency_key="read-42")
```

The record has the kind `clear` and the same `tag`. The TTL is 86400 seconds. On iOS the push wakes the app, which removes the notification with that tag. The platform does not promise the wake. Android and the service worker close the notification with that tag.

## What the app receives

The relay sends these messages. `<record>` is the base64url record.

| Message | Body | What the app does |
| --- | --- | --- |
| APNs notify | `{"aps": {"mutable-content": 1, "alert": {"title": "New notification"}}, "v": 1, "c": "<record>"}` | A Notification Service Extension decrypts `c`, sets the title and the body, and stores `tag` in `userInfo`. |
| APNs clear | `{"aps": {"content-available": 1}, "v": 1, "c": "<record>"}` | `application(_:didReceiveRemoteNotification:fetchCompletionHandler:)` decrypts it and removes the delivered notifications with that `tag`. |
| FCM notify and clear | `data: {"v": "1", "c": "<record>", "kind": "notify" or "clear", "tag": "<collapse_key>"}` | A `FirebaseMessagingService` decrypts it, then shows the notification or cancels it by `tag`. |

- An APNs clear needs the remote notifications background mode. The system can delay it or drop it. Apple advises at most two or three background pushes an hour.
- Send `priority="high"` for a visible notification: Android holds a normal message while the device sleeps.
- `decryptPushRecord` runs only while JavaScript runs. A closed app decrypts in native code. Test that code against `push-vectors.json`.

## Verify

`status()` with a relay and one iPhone:

```text
{'push.relay': {'needed': True, 'configured': True, 'healthy': True},
 'push.vapid': {'configured': True},
 'push.registrations': {'apns': 1, 'fcm': 0, 'webpush': 0}}
```

## Operate

The `/pushadmin` routes need `push.admin` and the admin node:

| Route | Arguments and effect |
| --- | --- |
| `POST configure_relay` | `url` (https), `credential` (up to 4096), `webpush=False` (`True`: Web Push uses it) |
| `POST rotate_vapid` | `subject` (`mailto:` or `https://`); **deletes all Web Push registrations** |

Call them over HTTP as a signed-in user, or in code:

```python
from types import SimpleNamespace
from stackemic.plugins.push import PushAdmin

operator = SimpleNamespace(id="ops", granted=("push.admin",), is_superuser=False, is_active=True)
admin = api.apps.push.astack(PushAdmin, principal=operator)
await admin.rotate_vapid(subject="mailto:ops@example.com")
await admin.status()
```

Full members and backups hold these secrets. With `webpush=True`, browsers need the
relay's key, not `vapid_key`.

## Relay contract

APNs and FCM need a relay with your keys. Run it behind TLS:

```bash
export PUSH_RELAY_CREDENTIALS_FILE=credentials.txt  # one per line
export APNS_KEY_FILE=AuthKey.p8 APNS_KEY_ID=ABC123 APNS_TEAM_ID=TEAM123
export APNS_TOPIC=app.example.chat
export FCM_SERVICE_ACCOUNT_FILE=service-account.json FCM_PROJECT_ID=my-project
# optional: APNS_PRODUCTION=0 (sandbox), VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY_FILE,
# VAPID_SUBJECT, PUSH_RELAY_HOST (127.0.0.1), PUSH_RELAY_PORT (8787)
uv add stackemic-push-relay
uv run stackemic-push-relay
```

`POST /v1/push` follows `contract/relay-v1.schema.json` of `stackemic-push`. It answers
`202` (accepted), `410` (device gone), `400`, `401`, or `413` (the job fails), and `502` or
`503` (the sender retries).

## Limits and failure behavior

| You see | Do this |
| --- | --- |
| `root has no network=` | Set `network=` on the root. |
| `Push routes take peer calls only` | Use a peer call, not HTTP. |
| `this node holds no replicated data` | Use a full member. |
| `push does not serve tenants` | Use a node without a tenant. |
| `only the network admin changes push settings` | Use the admin. |

Next: [Operate a Node Network](../09-operate/10-node-network.md).
