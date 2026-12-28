# `stackemic.mesh`

Pure contracts for the Stackemic peer-to-peer node network. This package never imports `stackemic.runtime`, `stackemic.tooling`, `stackemic.adapters`, or `stackemic.plugins`.

## Modules
- `config.py`: `Network` (including `lease_grace_seconds`, the wait after a lease deadline before another node can take it), `Service`, `NodeView`, policy types, the permission and queue-name checks.
- `errors.py`: error classes with stable `code` strings.
- `identity.py`: private key directory, Ed25519 seeds, node IDs, sign and verify.
- `certificates.py`: `Certificate`, `InviteTicket`, canonical JSON, issue and verify.
- `transport.py`: `PeerAddress` and the `PeerTransportProvider`, `PeerEndpoint`, `PeerConnection`, `PeerStream` protocols.
- `local.py`: in-process `LocalTransport` with partition control, for tests.
- `protocol.py`: protocol version 2 ALPNs, stream heads, and request, response, and stream answer envelopes.
- `framing.py`: the frame codec (head, text, bytes, and close frames) and the close codes.
- `channel.py`: `PeerChannel`, `PeerMessage`, and `PeerEvent`, the message surface of a peer stream.
- `loop.py`: `run_on_loop`, which runs peer work on the event loop that owns it, for a caller on any loop.
- `collections.py`: the collection manifest format for directory trees and its path and size rules.
- `admission.py`: `JobOffer`, `JobAdmission`, `ReleaseOutcome`, `JobPolicy` (admission and routing of one application), and the requirement and label rules.
- `resources.py`: `NodeCapacity`, `NodeResources`, `GraphicsCard`, `ResourceSample`, `JobDemand`, and `CapacityRefusal`.
- `routing.py`: the routing strategies, `place` (one node as a place for a job), and `decide` (take, refuse, or wait). Pure functions.
- `hlc.py`: hybrid logical clock; the string form orders like the clock.
- `values.py`: typed JSON encoding of replicated column values.
- `blobs.py`: `BlobRef` and SHA-256 validation for content-addressed blobs.
- `schema.py`: framework network tables (including `_stackemic_blobs` and `_stackemic_leases`, schema version 9) and schema constants.
- `leases.py`: the `Lease` handle, its records and views, and the checks of lease names, time limits, and metadata.
- `lease_errors.py`: lease error classes with stable `code` strings.
- `scope.py`: the network scope rule and the scope kinds, including `"network_task"` (`"local"` or `"network"`).

## Design rule
Transport providers only move authenticated bytes between node IDs. Membership, authorization, job routing, and replication live in `stackemic.runtime.network`. `cryptography` is imported only inside functions, after `require_cryptography()`, so `import stackemic` stays light. A provider may implement `address_for(node_id)` to give a dialable address for a node that is not bound in this process.
