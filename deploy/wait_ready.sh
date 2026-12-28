#!/bin/sh
set -u

BASE_URL="${1:-http://127.0.0.1:8000}"
ATTEMPTS="${2:-30}"
DELAY_SECONDS="${3:-1}"
CURL_BIN="${CURL_BIN:-curl}"
RUNTIME_TOOLS_TOKEN="${RUNTIME_TOOLS_TOKEN:-}"
HEALTH_OUTPUT="${HEALTH_OUTPUT:-/tmp/health.json}"
READY_OUTPUT="${READY_OUTPUT:-/tmp/ready.json}"

tmp_dir="$(mktemp -d)"
trap 'rm -rf "${tmp_dir}"' EXIT
health_tmp="${tmp_dir}/health.json"
ready_tmp="${tmp_dir}/ready.json"
ready=false
if ! rm -f "${HEALTH_OUTPUT}" "${READY_OUTPUT}"; then
  echo "cannot clear previous readiness evidence" >&2
  exit 1
fi

validate_payload() {
  python3 - "$1" "$2" <<'PY'
import json
import sys

path, kind = sys.argv[1:]
with open(path, encoding="utf-8") as handle:
    payload = json.load(handle)
if kind == "health":
    valid = payload.get("status") == "ok"
else:
    valid = payload.get("ok") is True and payload.get("code") == "ok"
raise SystemExit(0 if valid else 1)
PY
}

request_probe() {
  output="$1"
  url="$2"
  if [ -n "${RUNTIME_TOOLS_TOKEN}" ]; then
    "${CURL_BIN}" --fail --silent --show-error --write-out '%{http_code}' \
      --header "Authorization: Bearer ${RUNTIME_TOOLS_TOKEN}" \
      --output "${output}" "${url}"
  else
    "${CURL_BIN}" --fail --silent --show-error --write-out '%{http_code}' \
      --output "${output}" "${url}"
  fi
}

attempt=1
while [ "${attempt}" -le "${ATTEMPTS}" ]; do
  health_status="$(request_probe "${health_tmp}" "${BASE_URL}/_stackemic/health")"
  if [ "${health_status}" = 200 ] \
      && validate_payload "${health_tmp}" health \
      && ready_status="$(request_probe "${ready_tmp}" "${BASE_URL}/_stackemic/ready")" \
      && [ "${ready_status}" = 200 ] \
      && validate_payload "${ready_tmp}" ready; then
    if mv "${health_tmp}" "${HEALTH_OUTPUT}" \
        && mv "${ready_tmp}" "${READY_OUTPUT}"; then
      ready=true
      break
    fi
    rm -f "${HEALTH_OUTPUT}" "${READY_OUTPUT}"
  fi
  attempt=$((attempt + 1))
  sleep "${DELAY_SECONDS}"
done

if [ "${ready}" != true ]; then
  echo "readiness probes did not return validated success payloads" >&2
  exit 1
fi
