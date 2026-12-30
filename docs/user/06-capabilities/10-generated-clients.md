# Generated JavaScript and TypeScript clients

Stackemic generates a typed client from your application, so the frontend writes no URL. The client needs Node.js `>=24.18 <25` and npm `>=11.5.1 <12`.

## Call your endpoints

```python title="app.py"
from collections.abc import AsyncIterator

from stackemic import (
    DELETE, GET, POST, STREAM, BaseModel, DownloadFile, SchemaManagementConfig,
    Session, Stack, Stackemic,
)
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, mapped_column

class Task(Stack(BaseModel)):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str]

    @POST
    def add(self, title: str):
        task = Task(title=title)
        Session.add(task)
        Session.flush()
        return task

    @GET
    def list(self):
        return Session.query(Task).all()

    @STREAM
    @GET("watch")
    async def watch(self) -> AsyncIterator[dict[str, int]]:
        yield {"count": 1}
        yield {"count": 2}

    @GET("export")
    def export(self) -> DownloadFile:
        return DownloadFile.from_bytes(b"id,title\n", filename="tasks.csv")

    @DELETE("{id}")
    def remove(self, id: int) -> None:
        Session.delete(Session.get(Task, id))

api = Stackemic(
    "tracker", stacks=[Task], database=SQLite("tracker.db"), prefix="/api", mode="dev",
    schema_management=SchemaManagementConfig(mode="bootstrap"), policy_defaults={"auth": False},
)
```

```js title="calls.mjs"
import { createStackemic } from "./src/stackemic/client.mjs";

const { TaskStack } = createStackemic({
  baseUrl: "http://127.0.0.1:8000/api",
  timeoutMs: 5_000,
  retry: { attempts: 3 },
});

const task = await TaskStack.add({ title: "Book dentist" });
console.log(task);

for await (const event of await TaskStack.watch()) console.log(event.data);

const csv = await TaskStack.export();
console.log(csv.constructor.name, new TextDecoder().decode(csv));

console.log(await TaskStack.remove({ id: task.id }));
```

Run it:

```bash
uvicorn app:api.app &
npx stackemic-client sync --out src/stackemic --emit-module esm
node calls.mjs
```

```text
{
  id: 1,
  title: 'Book dentist',
  created_at: '2026-12-23T15:21:03.695262',
  updated_at: '2026-12-23T15:21:03.695269'
}
{ count: 1 }
{ count: 2 }
ArrayBuffer id,title

undefined
```

In Vite, import from `"stackemic"` instead. Installation, Vite, and `sync`:
[Serve and sync client artifacts](11-client-artifacts.md).

## Know what a method returns



| Endpoint | The method gives |
|---|---|
| JSON response | A promise of the typed value |
| Text response | A promise of a string |
| `@STREAM` (server-sent events) | An async iterable for one consumer. A server `event: error` raises `StackemicStreamError`. |
| `@WEBSOCKET` | A `StackemicSubscription`, at once |
| `-> None` with status 204 | `undefined` |
| `-> DownloadFile` | An `ArrayBuffer` |



A request that the backend refuses throws `StackemicHttpError`:

```js
try {
  await TaskStack.add({ title: 42 });
} catch (error) {
  console.log(error.name, error.status, error.code);
}
```

```text
StackemicHttpError 422 request_validation_failed
```

Authentication, cancellation, retries, and production routing are in
[Configure client requests and deployment](../03-guides/05-client-requests.md).

## Name the exports of a larger app



| Python | TypeScript export |
|---|---|
| Stack class `Task`, also in a merged child | `TaskStack` |
| Merged child with `App(billing, prefix="Billing")` | `BillingWorkspacesStack` for its `Workspaces` stack |
| Preserved child application | `apps.billing.InvoiceStack` |



To give a frontend only some endpoints, declare a
named client ([Serve and sync client artifacts](11-client-artifacts.md)) in `clients.py`.

## Call a node network from a light member

A light member, such as a browser page or a mobile app, calls the routes that a
[Node Network](15-node-network.md) exposes. It has its own certificate.

```python title="app.py: add a route and a network to the tracker"
from stackemic import Network
from stackemic.access import Access
from stackemic.adapters.iroh import Iroh

class Task(Stack(BaseModel)):
    ...

    @GET("count", permissions=["device"])
    def count(self):
        return {"tasks": Session.query(Task).count()}

api = Stackemic(
    ...,
    access=Access(permissions=("device",)),
    network=Network(
        transport=Iroh(relays=("https://relay.example.com",)),  # your relay
        roles=("admin",),
        expose=(Task.count,),
    ),
)
```

Run `stackemic network init --app app:api` once and serve the app. Make a ticket with
`stackemic network invite --app app:api --roles device`, and run `sync` again.

```js title="member.mjs: node member.mjs <ticket>"
import { LightMember, MemoryMemberStore, createPeerClient } from "@lunisticai/stackemic/peer";
import { irohNodeTransport } from "@lunisticai/stackemic/peer-node";
import { stackemicArtifacts } from "./src/stackemic/client.mjs";

const store = new MemoryMemberStore();
const transport = irohNodeTransport({ relays: ["https://relay.example.com"] });
const first = await LightMember.join(process.argv[2], { transport, store, application: "tracker" });
const peers = createPeerClient(first, stackemicArtifacts);
console.log(await peers.TaskStack.count(first.adminId)); // the node that made the ticket
await first.close(); // keeps the stored identity

const again = await LightMember.open({ transport, store }); // no new ticket
const [routeId] = Object.keys(stackemicArtifacts.peer_routes);
console.log(await again.call(again.adminId, routeId));
await again.forget(); // logout: clears the store
await LightMember.open({ transport, store }).catch((error) => console.log(error.name, error.code));
```

```text
{ tasks: 0 }
{ tasks: 0 }
PeerCallError not_joined
```

A stream or WebSocket route gives a `PeerChannel` with `sendText`, `sendBytes`, `receive`, and
`close`. The type `StackemicPeerClient` from `"stackemic"` types the client.

### Pick a transport



| Host | Import from `@lunisticai/stackemic/` | Transport |
|---|---|---|
| Node.js (needs `@number0/iroh` 2.0.0) | `peer-node` | `irohNodeTransport({ relays, bindAddress, allowInsecureRelays })` |
| Browser (relays only) | `peer-browser` | `irohBrowserTransport({ relays, module })` |
| Mobile app | `peer` | `bridgeTransport(bridge)` |



`bindAddress` and `allowInsecureRelays` (`http://` relays) are for tests.

`relaysOf(ticket)` gives a browser the relays of an invite ticket. It throws a `ProtocolError` when
the ticket has no relay that a browser can reach (`https` only;
`relaysOf(ticket, { allowInsecure: true })` also accepts `http` for a local relay). A stored member
gives the relays too: `relaysOf({ admin: state.adminAddress })` with the state of `store.load()`.

```ts
import { decodeTicket, irohBrowserTransport, relaysOf } from "@lunisticai/stackemic/peer-browser";
import * as iroh from "@lunisticai/stackemic/wasm";

const relays = relaysOf(decodeTicket(ticket));
const transport = irohBrowserTransport({ relays, module: iroh });
```

A git or `file:` install has no WebAssembly module for the browser, and `npm pack` does not build it.
Run `npm run build:wasm` (`wasm-pack` and a `wasm32` C compiler such as `clang`, or set
`CC_wasm32_unknown_unknown`), or pass a module that you built elsewhere.

### Manage a light member



| Member | Use |
|---|---|
| `call(nodeId, routeId, payload, headers?)` | Call a route |
| `openStream(nodeId, routeId, payload)` | Open a stream or WebSocket route |
| `refreshMembers(nodeId?)`, `refreshRevocations()` | Read the live members or the revoked nodes |
| `renewIfDue()` | Renew below a quarter of the lifetime. The idle timer also does it, and a role change also renews. |
| `nodeId`, `adminId`, `certificate`, `members`, `revokedNodes`, `openSessions`, `isRevoked` | Read the state |
| `on("connected" \| "closed" \| "revoked", listener)` | Listen. It returns the unsubscribe function. |





| Option of `join` and `open` | Default |
|---|---|
| `transport`, `store` | Required, as is `application` for `join` |
| `store` choices | `MemoryMemberStore` (lost at exit), `IndexedDbMemberStore("stackemic-member")` |
| `idleCheckMs` | `10000`; `0` turns the timer off |
| `revocationCheckMs` | `60000` |
| `labels` | The labels of the invite; an empty list sends none |
| `rpcTimeoutMs` | `30000` |
| `helloTimeoutMs` | `5000` for a hello, `15000` for a join |
| `maxBytes` | 1 MiB |
| `now` | `Date.now` |



Errors, such as `PeerRevokedError`, extend `PeerCallError` with `code` and `status`. An expired certificate gives
`CertificateExpiredError`: join again with a new ticket.

**After a role change** (`stackemic network grant`), the light member renews by itself and sends
the refused call or stream again. A full member other than the admin closes the session with 4002.
A call that runs at that moment can have run already. It raises `CertificateSupersededError`, and the
member does not repeat it:

```ts
import { CertificateSupersededError } from "@lunisticai/stackemic/peer";

try {
  await member.call(nodeId, routeId, payload);
} catch (error) {
  if (!(error instanceof CertificateSupersededError)) throw error;
  await member.call(nodeId, routeId, payload); // only for a route that is safe to run twice
}
```

A stream over the budget of the full member (`Network.light_stream_budget`) raises
`PeerStreamLimitError`, a retryable `PeerCallError` with the code `stream_limit`. Open the stream
again after another one closes. Route streams and WebSocket routes count; a call route holds no stream.

The hello sends the display labels of the invite, and a full member shows them in
`LightSessionView.labels`.

### Events of a light member

`member.on(event, listener)` returns a function that removes the listener.



| Event | Meaning |
|---|---|
| `connected` | A new session with a full member is open: the first one, or one after a lost connection. |
| `closed` | A session ended, with the close code and the reason. |
| `revoked` | The network revoked this light member. `member.isRevoked` is then true, and the member needs a new invite. It fires once, and never because the admin revoked a full member. |



A revoked full member does not say that it is revoked. While a session with a full member other than
the admin is open, the light member asks the admin for the revoked nodes every 60 s
(`revocationCheckMs`) and closes the sessions that the answer names.

### Lost connections

When the transport ends, for example when the app goes to the background, the sessions and the streams end.
`LightMember.open({ transport, store })` opens the stored member again with the same key and certificate. A call opens its session on demand.
A `RecoveringStream` opens a stream again after a loss:

```ts
import { RecoveringStream, recoversOn, withFullMember } from "@lunisticai/stackemic/peer";

const stream = new RecoveringStream({
  open: () => withFullMember(member, (nodeId) => peers.Changes.follow(nodeId)),
  start: (channel) => channel.sendText(JSON.stringify({ after: position })),
  message: (message) => show(message.data),
  state: (state) => setBadge(state), // connecting, open, waiting, ended
  recovers: recoversOn(member),
});
document.addEventListener("visibilitychange", () => stream.wake());
const { error } = await stream.ended; // null after a normal close
```

- `open` runs for each new channel, and `start` sends its first frames. Send the position that you reached: the stream does not repeat lost messages in either direction.
- The delay starts at 250 ms and doubles up to 15 s, with a random part. `wake()` ends the delay. `restart()` leaves a channel that can be dead without a close, for example after a phone slept.
- The stream ends after a normal close, a refusal, a revoked or expired member, an error of `message`, and `close()`.
- `withFullMember(member, action, { accepts })` runs the action on one full member, and on the next one when a member is away. It prefers the members with an open session. When that session ends while the action runs, the action runs once more on a new session. Use it for reads and for actions that may run twice. Data that one node owns needs that node: call it by its node ID.
- `retry(action, { attempts })` repeats an action after `PeerUnavailableError`, `PeerStreamLimitError`, and a stream close that can recover (`isRetryable`). Pass `retries` for an action that must not run twice.
- With `recoversOn(member)` a stream also moves away from a revoked full member. Leave it out for a stream that only one node can serve.

### Full members that stop answering

A connection can stay open while its calls get no answer. After a call or a stream open that times out, the member asks the
same session for a small answer, for at most 5 s:

```mermaid
flowchart TD
  A[A call times out] --> B{Does the session answer the check?}
  B -- yes --> C[Only this call fails]
  B -- no --> D[The member closes the session]
  D --> E[Its other calls and streams end]
  D --> F[The next call dials a new session]
  E --> G[A RecoveringStream opens again]
```

- The call throws `PeerUnavailableError` in both cases. The full member may have run it.
- The `closed` event of a session that the member left has the code 1001 and the reason `the peer does not answer`.
- A stream that is open while no call runs is not checked. Call `restart()` on it when the app returns from the background.

### Load the WebAssembly module

The app imports the WebAssembly module and gives it to the transport, so its bundler finds the `.wasm` file:

```mermaid
flowchart LR
    A["App"] -->|"import"| W["@lunisticai/stackemic/wasm"] --> F["iroh_wasm_bg.wasm"]
    A -->|"module"| T["irohBrowserTransport"]
    W --> T
```

| Host | How the `.wasm` file loads |
| --- | --- |
| Vite, or a page without a bundler | `module: iroh`: the module finds its file with `import.meta.url` |
| Metro (Expo web) | The app imports the file as an asset and passes its URL |

Metro has no `import.meta.url`. Add `wasm` to `resolver.assetExts` in `metro.config.js`, then pass the file:

```ts
import * as iroh from "@lunisticai/stackemic/wasm";
import wasmFile from "@lunisticai/stackemic/wasm/iroh_wasm_bg.wasm";
import { irohBrowserTransport } from "@lunisticai/stackemic/peer-browser";

const module = {
  default: () => iroh.default({ module_or_path: wasmFile }),
  WasmEndpoint: iroh.WasmEndpoint,
};
const transport = irohBrowserTransport({ relays, module });
```

The endpoint waits 5 seconds at most for its relay. When no relay answers, it still starts, and the next connection
to a member fails with `PeerUnavailableError` after about 30 seconds.

### Phones

A Capacitor app runs the browser transport (`peer-browser`) in its WebView and needs no native code of Stackemic.
A test app ran join, call, byte stream, WebSocket route, 5 minutes in the background, renewal, and revocation:

| Host | Engine | Result |
| --- | --- | --- |
| Android 16 emulator | WebView 133 | Passed |
| Android 14 emulator | WebView 113 | Passed |
| Android 13 emulator | WebView 109 | Passed |
| Android 12 emulator | WebView 91 | Failed: the policy value `wasm-unsafe-eval` does not allow WebAssembly |
| Desktop Chromium and WebKit of Playwright on Linux | | Join, byte stream, WebSocket route, and reopen from IndexedDB passed |

iOS WKWebView is not tested. A WebView updates apart from Android, so the limit is the WebView version, not the Android version.

```mermaid
sequenceDiagram
    participant App as WebView page
    participant Relay
    participant Admin as Full member (admin)
    App->>Relay: LightMember.join(ticket)
    Relay->>Admin: join, then hello with the invite labels
    Admin-->>App: certificate, members, labels
    Note over App: The app goes to the background: sessions and streams end
    App->>App: LightMember.open(store)
    App->>Admin: renewIfDue() when a quarter of the lifetime is left
    App->>Admin: open the streams again
```

The app passed with this content security policy, plus the address of its relay in `connect-src`:

```text
default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline';
connect-src 'self' https://relay.example.com wss://relay.example.com; object-src 'none'; base-uri 'none'
```

A local `http` relay also needs `server.cleartext` in `capacitor.config.json`; do not set it in production.
A push that arrives while the app is closed needs native code of the app; see [Push](../07-plugins/13-push.md).

A fully native host implements two contracts itself:

- `NativeBridge` on iroh-ffi: `bind`, `connect`, `openStream`, `write`, `read`, `finish`, `reset`,
  `stop`, `closeConnection`, `connectionClosed`, `closeEndpoint`.
- `MemberStore`, kept in the Keychain on iOS or the Keystore on Android.



| Rule for a `NativeBridge` host | Reason |
| --- | --- |
| Use iroh-ffi 2.0.0 or later. | Some networks refuse segmented UDP sends, such as the one of the Android emulator. With iroh-ffi 1.2.0, each message of more than one packet then waits until the next connection. |
| Refuse every incoming connection. | A light member only dials. |
| Send `reasonText` without change as the QUIC close reason. | The other side reads the close code from it. |
| `stop` cancels a pending `read` of the stream, and `reset` cancels a pending `write`, before the native call. | iroh-ffi holds one lock for the whole `read` or `write`. Without the cancel, the peer gets the `stop` or the `reset` late. |



Android: a third-party report says that async calls of `computer.iroh:iroh` through JNA hang. Use
JNI bindings that Gobley generates, a build from source, or blocking calls on a dedicated thread.

`npm run test:e2e:peer` runs the browser proof (`tests/peer/browser/run.mjs`): `iroh-relay --dev`
on port 3340, the fixture `tests/peer/fixtures/full_member.py`, a static server, then
`playwright.peer.config.ts`. First run `npm run build` and `npm run build:wasm`, and put
`iroh-relay` on `PATH` (`cargo install iroh-relay --version 1.2.0 --locked --features server`).
`STACKEMIC_PEER_BROWSER=webkit` runs it in the WebKit of the Playwright container (needs Docker).

`npm run test:e2e:webview -- --api N` runs the WebView proof on an Android emulator
(`tests/peer/webview`). It needs JDK 21 (`JAVA_HOME`, else mise), the Android SDK with the system image
of the API level (`ANDROID_HOME`), KVM, and both builds. `npm run measure:peer` measures the relay path
(`tests/peer/measure`, needs Docker); `--android` runs it in the app and `--relay-config FILE` passes a
relay configuration.

## Next step

- [Build the tracker frontend](../02-tutorial/02-frontend.md) builds a Vite interface on these methods.
- [Use the client with React Query](../03-guides/03-react-query.md) and [Expose client methods to browser agents](../03-guides/04-browser-agents.md).
