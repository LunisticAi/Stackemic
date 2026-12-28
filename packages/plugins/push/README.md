# stackemic-push

Push notifications from a Stackemic network to its light members, with end-to-end encryption.

A light member is a node without replicated data, such as a phone app. It registers its push endpoint on a full member. The full members send notifications on behalf of the application. The platform sees only ciphertext.

## Model

`push_application(database)` is a Stackemic application that you merge into the root of a network.

```python
from stackemic import JobsConfig, Network, Stackemic
from stackemic.access import Access
from stackemic.databases import SQLite
from stackemic.plugins.push import PUSH_ADMIN, PUSH_REGISTER, push_application

root = Stackemic(
    "root",
    stacks=[Notifications],
    apps=[push_application(SQLite("push.db"))],
    apps_modes={"push": "merge"},
    database=SQLite("root.db"),
    jobs=JobsConfig(),
    access=Access(roles={"phone": (PUSH_REGISTER,), "operator": (PUSH_ADMIN,)}),
    network=Network(transport=transport, roles=("runner",), data_permissions=("admin", "runner")),
)
```

- The root grants `push.register` to the roles of light members and `push.admin` to the operator.
- A light member calls `Push.register` on a full member as a peer call. The full member stores one row for the caller, keyed by its node ID, with the certificate of the caller. The row replicates (`multi_writer`).
- Root code on any full member sends with `Push.send(self, targets, payload, collapse_key=..., idempotency_key=..., ttl_seconds=...)` and removes a notification with `Push.clear(self, targets, collapse_key=..., idempotency_key=...)`. `targets` is `"all"` or a list of node IDs.
- Each full member checks the stored certificate on every send and on every attempt: it must be valid, not revoked, not superseded and not expired, and it must hold `push.register`. A member that fails is skipped. A revoked member loses its row.
- One durable local job delivers each message and retries until the TTL ends.
- The push application refuses to serve a node whose certificate has a tenant.

The admin of the network configures transports with the routes of `PushAdmin`: `configure_relay`, `rotate_vapid` and `status`. They run on the admin node only.

## Delivery guarantee

One send per idempotency key. At least one delivery to the platform while the TTL lasts. A duplicate has the same collapse_key, so it replaces the first notification on the device. Delivery is not exactly once: a retry after a timeout can reach the platform twice.

## Size limits

The plaintext is encrypted into one record of at most 4096 bytes.

- Web Push: the record, at most 4096 bytes.
- APNs: the base64url record, at most 3840 characters.
- FCM: the base64url record, at most 4000 characters.

A payload over the limit of any target raises `PushPayloadTooLarge` with `platform`, `size` and `limit`, and queues nothing. Send a short title and a reference that the app reads with a peer call.

## Encryption

RFC 8291 (Web Push message encryption) with the `aes128gcm` content coding of RFC 8188, one record. The receiver generates a P-256 key pair and a 16 byte auth secret (`generatePushKeys` in `@stackemic/typescript/push`) and registers `p256dh` and `auth`.

The plaintext is UTF-8 JSON: `{"v": 1, "kind": "notify" | "clear", "tag": <collapse_key>, "data": <JSON or null>, "data_b64": <base64url or null>}`. APNs and FCM carry the record as `{"v": 1, "c": "<base64url record>"}`. The TypeScript client decrypts with `decryptPushRecord` and reads the plaintext with `parsePushEnvelope`. Python and TypeScript tests read the same vectors in `src/vectors/push-vectors.json`.

## Clear

A clear message has `kind` `clear` and the same `tag` as the notification.

- iOS: a background push (`content-available`) wakes the app, not the notification service extension. The app removes the delivered notification with that tag. The platform does not guarantee a background wake, so a clear can arrive late or not at all.
- Android: the app removes the notification with that tag when it handles the data message.
- Web Push: the service worker closes the notification with that tag. A `Topic` header lets the push service replace a queued message that has not been delivered yet.

## What the app receives

The relay sends these messages. `<record>` is the base64url record.

| Message | Body | What the app does |
| --- | --- | --- |
| APNs notify | `{"aps": {"mutable-content": 1, "alert": {"title": "New notification"}}, "v": 1, "c": "<record>"}` | A Notification Service Extension of the app decrypts `c`, sets the title and the body, and stores `tag` in `userInfo`. |
| APNs clear | `{"aps": {"content-available": 1}, "v": 1, "c": "<record>"}` | `application(_:didReceiveRemoteNotification:fetchCompletionHandler:)` of the app decrypts it and removes the delivered notifications with that `tag`. |
| FCM notify and clear | `data: {"v": "1", "c": "<record>", "kind": "notify" or "clear", "tag": "<collapse_key>"}` | A `FirebaseMessagingService` of the app decrypts it, then shows the notification or cancels it by `tag`. |

- An APNs clear needs the remote notifications background mode. The system can delay it or drop it. Apple advises at most two or three background pushes an hour.
- Send `priority="high"` for a visible notification: Android holds a normal message while the device sleeps.
- `decryptPushRecord` runs only while JavaScript runs. A closed app decrypts in native code. Test that code against `push-vectors.json`.

## VAPID and the relay credential

`rotate_vapid` makes a VAPID pair and stores it in a replicated table that only the admin writes. Every data member, and every backup of a data member, holds the private key. The relay credential has the same exposure. Treat both as secrets of the whole data tier.

Rotation deletes every `webpush` registration, because a subscription is bound to the old application server key. Apps register again with the new key from `Push.vapid_key`.

## Relay contract

APNs and FCM need credentials of the application owner. A relay holds them and exposes one endpoint, `POST /v1/push`. The JSON schema is `src/contract/relay-v1.schema.json`, the example frames are in `src/contract/examples/`, and the TypeScript types are in `@stackemic/typescript/push`. The package `stackemic-push-relay` is a reference relay.

| Answer | Meaning |
| --- | --- |
| 202 | The platform accepted the message. |
| 410 | The registration is gone. The full member deletes it. |
| 400 | The request breaks the contract. No retry. |
| 429, 503 | Retry after `Retry-After`. |

## Tables

`stackemic_push_registrations` and `stackemic_push_settings` replicate. `stackemic_push_sends` stays local. Create the revisions with `alembic revision --autogenerate`.
