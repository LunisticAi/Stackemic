# stackemic-push-relay

A reference relay for the push contract of `stackemic-push`. It forwards one encrypted record to APNs, FCM or, optionally, a Web Push service. It stores nothing and logs no token, endpoint or record.

## Run

```bash
export PUSH_RELAY_CREDENTIALS_FILE=credentials.txt   # one bearer credential per line
export APNS_KEY_FILE=AuthKey.p8 APNS_KEY_ID=ABC123 APNS_TEAM_ID=TEAM123 APNS_TOPIC=app.example.chat
export FCM_SERVICE_ACCOUNT_FILE=service-account.json FCM_PROJECT_ID=my-project
stackemic-push-relay
```

| Variable | Meaning |
| --- | --- |
| `PUSH_RELAY_CREDENTIALS_FILE` | One accepted bearer credential per line. |
| `APNS_KEY_FILE`, `APNS_KEY_ID`, `APNS_TEAM_ID`, `APNS_TOPIC` | The team key (`.p8`) and the default topic. |
| `APNS_PRODUCTION` | `1` (default) or `0` for the sandbox. |
| `FCM_SERVICE_ACCOUNT_FILE`, `FCM_PROJECT_ID` | The service account of the Firebase project. |
| `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY_FILE`, `VAPID_SUBJECT` | Optional: Web Push through this relay. |
| `PUSH_RELAY_HOST`, `PUSH_RELAY_PORT` | Default `127.0.0.1` and `8787`. |

Web Push requests go to public addresses only. They use `HTTPS_PROXY`, `ALL_PROXY`, and `NO_PROXY`; the relay does not start with a proxy address that it cannot use. A proxy looks up the name itself, so configure it to refuse your private network.

Run it behind TLS. Configure the network with `PushAdmin.configure_relay(url=..., credential=...)`.

## Contract

`POST /v1/push` with `Authorization: Bearer <credential>` takes the `PushRequest` of `stackemic-push` (`src/contract/relay-v1.schema.json` in that package). Answers: 202 accepted, 410 `{"reason": "gone"}`, 400 `{"reason": "invalid", "detail": ...}`, 401 for an unknown credential, 413 for a record over 5464 characters, and 503 with `Retry-After` when the platform throttles or fails. `GET /v1/health` answers 200 without a credential.

## Logging

One line per request: platform, upstream status and the first 12 hex characters of the SHA-256 of the endpoint. Never the record, the endpoint, a token or a credential.
