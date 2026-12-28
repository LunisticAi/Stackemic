# Run one shell command as the remote node of the distant test, on this machine.
#
# Usage: sh docker_launch.sh "<command>". The command runs from the repository root of the
# end-to-end image (/app) in a new container on its own Docker network with internet access, so
# it reaches the admin node only over the internet relay in STACKEMIC_E2E_RELAYS. It proves the
# public relay and the internet path, not hole punching between two different NATs (use
# STACKEMIC_E2E_REMOTE_LAUNCH for a second machine). Exits with the status of the command.
set -eu

if [ "$#" -ne 1 ]; then
    echo "usage: docker_launch.sh '<command>'" >&2
    exit 2
fi

network="stackemic-e2e-remote-$$"
docker network create "$network" >/dev/null
trap 'docker network rm "$network" >/dev/null 2>&1 || true' EXIT

docker run --rm \
    --network "$network" \
    --entrypoint /bin/sh \
    --workdir /app \
    --env UV_NO_SYNC=1 \
    stackemic-e2e-node:local \
    -c "$1"
