#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Run sandboxd's live tests on a Docker host with gVisor (runsc registered as a Docker runtime), against a
# throwaway stack that shares nothing with a running Virelo: its own networks, volume, socket proxy,
# sandboxd and images, all named $NAME-*. Nothing is published on a host port; no sudo is needed (the user
# must be able to use Docker). Everything is removed afterwards unless KEEP=1.
#
#   services/sandboxd/tests/live/run-on-host.sh            # build, start, test, clean up
#   KEEP=1 services/sandboxd/tests/live/run-on-host.sh -k memory
#   NETWORK_TESTS=0 ...                                     # skip the tests that need internet access
#   BACKEND_IMAGE=virelo/backend:local ...                  # the egress proxy's image (default: built here)
set -euo pipefail

NAME=${NAME:-vdev-coding}
P="$NAME-sbx-"
HERE=$(cd "$(dirname "$0")" && pwd)
SBXD=$(cd "$HERE/../.." && pwd)
IMG=$(cd "$SBXD/../sandbox-image" && pwd)
VOL="$NAME-projects"
# Project networks come from their own pool, so they never meet a running Virelo's.
POOL=${POOL:-10.253.192.0/20}
TOKEN=$(head -c 32 /dev/urandom | base64 | tr -d '/+=\n' | head -c 40)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

cleanup() {
  docker ps -aq --filter "name=^${P}" | xargs -r docker rm -f >/dev/null
  docker rm -f "$NAME-tester" "$NAME-sandboxd" "$NAME-proxy" "$NAME-egressproxy" >/dev/null 2>&1 || true
  docker network ls -q --filter "name=^${P}net-" | xargs -r docker network rm >/dev/null 2>&1 || true
  docker network rm "$NAME-net" "$NAME-dock" "$NAME-egress" >/dev/null 2>&1 || true
  docker volume rm "$VOL" >/dev/null 2>&1 || true
  docker image rm "$NAME-sandbox:test" "$NAME-sandboxd:test" "$NAME-sandboxd-test:test" "$NAME-backend:test" \
    >/dev/null 2>&1 || true
}
if [ "${KEEP:-0}" != 1 ]; then trap 'cleanup; rm -rf "$WORK"' EXIT; fi

docker info --format '{{json .Runtimes}}' | grep -q runsc || { echo "runsc is not a Docker runtime here" >&2; exit 1; }

echo "== building images"
docker build -q -t "$NAME-sandbox:test" "$IMG" >/dev/null
docker build -q --target final -t "$NAME-sandboxd:test" "$SBXD" >/dev/null
docker build -q --target test -t "$NAME-sandboxd-test:test" "$SBXD" >/dev/null
if [ -z "${BACKEND_IMAGE:-}" ]; then
  docker build -q -t "$NAME-backend:test" "$SBXD/../../backend" >/dev/null
  BACKEND_IMAGE="$NAME-backend:test"
fi

echo "== starting $NAME-proxy and $NAME-sandboxd"
docker network create --internal "$NAME-net" >/dev/null
docker network create --internal "$NAME-dock" >/dev/null
docker network create -o com.docker.network.bridge.enable_icc=false "$NAME-egress" >/dev/null
# The egress proxy: on the internet-facing network only; sandboxd connects it to each project network.
docker run -d --name "$NAME-egressproxy" --network "$NAME-egress" \
  --user 10001:10001 --read-only --cap-drop ALL --security-opt no-new-privileges:true --memory 256m \
  --sysctl net.ipv4.ip_unprivileged_port_start=53 \
  -e VIRELO_EGRESS_DNS_LISTEN=0.0.0.0:53 -e "VIRELO_EGRESS_SANDBOX_NETS=$POOL" \
  "$BACKEND_IMAGE" virelo-egress >/dev/null
docker volume create "$VOL" >/dev/null
VOLDIR=$(docker volume inspect -f '{{.Mountpoint}}' "$VOL")
# The token is handed over as a file (sandboxd runs as uid 10001, so it must be readable by others).
printf '%s' "$TOKEN" >"$WORK/token" && chmod 644 "$WORK/token"
docker run -d --name "$NAME-proxy" --network "$NAME-dock" \
  --user 0:0 --read-only --cap-drop ALL --security-opt no-new-privileges:true --memory 64m \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  wollomatic/socket-proxy:1.14.0@sha256:fead157c4de4092461267092be49c993c2e6dd296a54c89ed04b8c870016b045 \
  -listenip=0.0.0.0 "-allowfrom=$NAME-sandboxd,$NAME-tester" -loglevel=INFO \
  "-allowHEAD=^(/v1\.[0-9]+)?/_ping$" \
  "-allowGET=^(/v1\.[0-9]+)?/_ping$|^/v1\.[0-9]+/(containers/json|containers/${P}[a-z0-9-]+/json|exec/[a-f0-9]+/json|networks|networks/${P}net-[a-z0-9-]+)$" \
  "-allowPOST=^/v1\.[0-9]+/(containers/create|containers/${P}[a-z0-9-]+/(start|stop|kill|exec)|exec/[a-f0-9]+/(start|resize)|networks/create|networks/${P}net-[a-z0-9-]+/(connect|disconnect))$" \
  "-allowDELETE=^/v1\.[0-9]+/(containers/${P}[a-z0-9-]+|networks/${P}net-[a-z0-9-]+)$" \
  "-allowbindmountfrom=$VOLDIR" >/dev/null
docker run -d --name "$NAME-sandboxd" --network "$NAME-net" \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true --memory 256m --pids-limit 256 \
  --tmpfs /tmp:size=16m -v "$VOL:/projects" -v "$WORK/token:/run/secrets/sandboxd.token:ro" \
  -e SANDBOXD_TOKEN_FILE=/run/secrets/sandboxd.token -e "DOCKER_URL=http://$NAME-proxy:2375" \
  -e "SANDBOX_NAME_PREFIX=$P" -e "SANDBOX_OWNER=$NAME" \
  -e "SANDBOX_IMAGES={\"dev\":\"$NAME-sandbox:test\"}" \
  -e "SANDBOX_PROJECTS_HOST_DIR=$VOLDIR" -e "SANDBOX_EGRESS_CONTAINER=$NAME-egressproxy" -e "SANDBOX_NET_POOL=$POOL" \
  -e SANDBOX_CPUS=1 -e SANDBOX_MEMORY_MB=512 -e SANDBOX_PIDS=128 -e SANDBOX_DISK_MB=128 -e SANDBOX_FILE_MB=64 \
  -e SANDBOX_TMP_MB=64 -e SANDBOX_IDLE_S=45 -e SANDBOX_REAP_INTERVAL_S=5 -e SANDBOX_MAX_RUNNING=6 \
  "$NAME-sandboxd:test" >/dev/null
docker network connect "$NAME-dock" "$NAME-sandboxd"
sleep 3

echo "== live tests"
docker create --name "$NAME-tester" --network "$NAME-net" --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges:true \
  -e "SANDBOXD_URL=http://$NAME-sandboxd:8000" -e "SANDBOXD_TOKEN=$TOKEN" \
  -e "PROXY_URL=http://$NAME-proxy:2375" -e "SANDBOX_PREFIX=$P" -e SANDBOX_IDLE_S=45 \
  -e "NETWORK_TESTS=${NETWORK_TESTS:-1}" \
  "$NAME-sandboxd-test:test" python -m pytest -q -rA tests/live "$@" >/dev/null
docker network connect "$NAME-dock" "$NAME-tester"
status=0
docker start -a "$NAME-tester" || status=$?
docker rm -f "$NAME-tester" >/dev/null
exit $status
