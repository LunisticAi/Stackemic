# Production baseline

The application that `deploy/Dockerfile` runs. It shows the settings of a deployed Stackemic
application, not a feature.

| File in `src/production_baseline/` | Role |
| --- | --- |
| `domains/items/stack.py` | The `items` table and its endpoints |
| `auth.py` | The access policy: one bearer token for the deployment |
| `observability.py` | JSON logs and the OpenTelemetry providers |
| `app.py` | `Stackemic(...)` with `mode="prod"`, schema verification, and required telemetry |

## Run the container

From the repository root, `make release-container` builds the image and exercises it with
`deploy/exercise_container_baseline.sh`: access refusal, a write, a backup, a restore drill, and a
restore.

The container upgrades the schema with `deploy/prestart.py` before the server starts. The server
then verifies the schema and never changes it.

## Settings

| Variable | Meaning |
| --- | --- |
| `STACKEMIC_PRODUCTION_BASELINE_DATABASE` | Absolute path of the SQLite file. Required. |
| `STACKEMIC_CONTAINER_SMOKE_TOKEN` | Bearer token for all routes. Without it, every call is refused. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | OpenTelemetry collector. Default: `http://otel-collector:4317`. |

An application with user accounts registers the `Auth` plugin instead of `auth.py`.
