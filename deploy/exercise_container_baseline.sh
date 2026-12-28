#!/bin/sh
set -eu

COMPOSE="docker compose -f deploy/docker-compose.yml"
DATABASE="/var/lib/stackemic/production-baseline.sqlite3"
BACKUPS="/var/backups/stackemic"
RUNTIME_TOOLS_TOKEN="$STACKEMIC_CONTAINER_SMOKE_TOKEN"
export RUNTIME_TOOLS_TOKEN
RUN_TMP="$(mktemp -d "${TMPDIR:-/tmp}/stackemic-container-smoke.XXXXXX")"
trap 'rm -rf "$RUN_TMP"' EXIT HUP INT TERM

resolve_base_url() {
  published="$($COMPOSE port stackemic 8000)"
  BASE_URL="http://127.0.0.1:${published##*:}"
}

verify_release_identity() {
  container_id="$($COMPOSE ps -q stackemic)"
  image_id="$(docker inspect --format '{{.Image}}' "$container_id")"
  image_version="$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' "$image_id")"
  image_revision="$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image_id")"
  test "$image_version" = "$STACKEMIC_RELEASE_VERSION"
  test "$image_revision" = "$STACKEMIC_RELEASE_REVISION"
  resource_attributes="$($COMPOSE exec -T stackemic python -c \
    'import json; from stackemic.plugins.telemetry.config import TelemetryConfig; print(json.dumps(TelemetryConfig().get_resource_attributes()))')"
  echo "$resource_attributes" | jq -e --arg version "$STACKEMIC_RELEASE_VERSION" \
    '."service.version" == $version and ."deployment.environment" == "production"' >/dev/null
}

$COMPOSE up -d --no-build
resolve_base_url
deploy/wait_ready.sh "$BASE_URL" 30 1 || {
  $COMPOSE logs
  exit 1
}
verify_release_identity

if curl -fsS "$BASE_URL/api/items" >"$RUN_TMP/unauthenticated.json"; then
  echo "expected unauthenticated /api/items to be rejected"
  exit 1
fi
create_response="$(curl -fsS -X POST "$BASE_URL/api/items" \
  -H "Authorization: Bearer $STACKEMIC_CONTAINER_SMOKE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"persisted-before-recreate"}')"
echo "$create_response" | jq -e '.name == "persisted-before-recreate"' >/dev/null
item_id="$(echo "$create_response" | jq -r '.id')"
list_response="$(curl -fsS "$BASE_URL/api/items" \
  -H "Authorization: Bearer $STACKEMIC_CONTAINER_SMOKE_TOKEN")"
echo "$list_response" | jq -e \
  'map(.name) | contains(["persisted-before-recreate"])' >/dev/null

$COMPOSE exec -T stackemic python /app/deploy/backup_sqlite.py \
  --database "$DATABASE" --backup-directory "$BACKUPS" >"$RUN_TMP/backup-receipt.json"
backup_path="$(jq -r '.backup' "$RUN_TMP/backup-receipt.json")"
$COMPOSE run --rm --no-deps --entrypoint python stackemic \
  /app/deploy/restore_drill.py --backup "$backup_path" \
  --report "$BACKUPS/restore-drill.json" \
  --max-rpo-seconds 900 --max-rto-seconds 3600 \
  >"$RUN_TMP/restore-drill.json"
jq -e '.objective_met == true and .integrity == "ok"' \
  "$RUN_TMP/restore-drill.json" >/dev/null

$COMPOSE down
$COMPOSE up -d --no-build
resolve_base_url
deploy/wait_ready.sh "$BASE_URL" 30 1
list_response="$(curl -fsS "$BASE_URL/api/items" \
  -H "Authorization: Bearer $STACKEMIC_CONTAINER_SMOKE_TOKEN")"
echo "$list_response" | jq -e \
  'map(.name) | contains(["persisted-before-recreate"])' >/dev/null

curl -fsS -X DELETE "$BASE_URL/api/items/$item_id" \
  -H "Authorization: Bearer $STACKEMIC_CONTAINER_SMOKE_TOKEN" >/dev/null
curl -fsS -X POST "$BASE_URL/api/items" \
  -H "Authorization: Bearer $STACKEMIC_CONTAINER_SMOKE_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"name":"created-after-backup"}' >/dev/null

$COMPOSE stop stackemic
$COMPOSE run --rm --no-deps --entrypoint python stackemic \
  /app/deploy/restore_sqlite.py --database "$DATABASE" --backup "$backup_path"
$COMPOSE start stackemic
resolve_base_url
deploy/wait_ready.sh "$BASE_URL" 30 1
restored_response="$(curl -fsS "$BASE_URL/api/items" \
  -H "Authorization: Bearer $STACKEMIC_CONTAINER_SMOKE_TOKEN")"
echo "$restored_response" | jq -e \
  'map(.name) == ["persisted-before-recreate"]' >/dev/null
