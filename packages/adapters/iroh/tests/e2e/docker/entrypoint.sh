# Initialise or join the network once, then serve the node. Any failed command stops the node.
set -eu

if [ "${STACKEMIC_E2E_ADMIN:-}" = "1" ] && [ ! -f "${STACKEMIC_E2E_DATA}/keys/network.key" ]; then
    stackemic network init --app node_app:api
fi
if [ -n "${STACKEMIC_E2E_TICKET:-}" ] && [ ! -f "${STACKEMIC_E2E_DATA}/keys/certificate.json" ]; then
    stackemic network join --app node_app:api "${STACKEMIC_E2E_TICKET}"
fi
exec uvicorn node_app:app --host 0.0.0.0 --port 8000
