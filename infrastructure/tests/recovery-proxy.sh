#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Test the recovery service and its filtering Docker socket proxy with throwaway containers.
#
#   infrastructure/tests/recovery-proxy.sh
#
# Creates only containers, a network and a volume named vdev-ops-*, never publishes ports, never touches
# the running Virelo stack (the throwaway containers carry the compose project label "vdevops"), and removes
# everything it created on exit. Needs a docker-group user.
set -uo pipefail
here=$(cd "$(dirname "$0")/../.." && pwd)
P=vdev-ops
NET=$P-net
TOKEN=$(head -c 48 /dev/urandom | base64 | tr -d '/+=' | head -c 48)
fails=0

cleanup() {
  docker rm -f $P-proxy $P-recovery $P-target $P-pg $P-other $P-client >/dev/null 2>&1
  docker volume rm $P-state >/dev/null 2>&1
  docker network rm $NET >/dev/null 2>&1
  docker rmi $P-recovery:test >/dev/null 2>&1
}
trap cleanup EXIT
cleanup

docker build -q -t $P-recovery:test "$here/services/recovery" >/dev/null || { echo "build failed"; exit 1; }
docker network create --internal $NET >/dev/null
docker volume create $P-state >/dev/null
docker run -d --name $P-proxy --network $NET --user 99:99 --group-add "$(stat -c %g /var/run/docker.sock)" \
  --read-only --cap-drop ALL --security-opt no-new-privileges:true --memory 64m \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -v "$here/services/recovery/haproxy.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro" haproxy:3.2.28-alpine >/dev/null
for svc in dummy postgres; do
  docker run -d --name "$P-$([[ $svc == dummy ]] && echo target || echo pg)" --network none \
    --label com.docker.compose.project=vdevops --label "com.docker.compose.service=$svc" \
    busybox:1.37 sleep 100000 >/dev/null
done
# A container of ANOTHER compose project: the recovery service must never find or restart it.
docker run -d --name $P-other --network none --label com.docker.compose.project=vdevops-other \
  --label com.docker.compose.service=other busybox:1.37 sleep 100000 >/dev/null
start_recovery() {
  docker run -d --name $P-recovery --network $NET --read-only --cap-drop ALL \
    --security-opt no-new-privileges:true --memory 64m -v $P-state:/state \
    -e RECOVERY_TOKEN="$TOKEN" -e RECOVERY_DOCKER_HOST=$P-proxy -e RECOVERY_PROJECT=vdevops \
    -e RECOVERY_RESTARTABLE=dummy,other -e RECOVERY_MIN_GAP_S=0 -e RECOVERY_MIN_GAP_MANUAL_S=0 \
    $P-recovery:test >/dev/null
}
start_recovery
sleep 3

# One client container runs all probes; output lines are "PASS ..." or "FAIL ...".
cat >"/tmp/$P-probe.sh" <<'PROBE'
#!/bin/sh
PX=http://vdev-ops-proxy:2375
RC=http://vdev-ops-recovery:8000
T="Authorization: Bearer $TOKEN"
TID=$(curl -s "$PX/containers/json?all=1" | tr '{' '\n' | grep '"/vdev-ops-target"' | sed -n 's/.*"Id":"\([0-9a-f]*\)".*/\1/p' | head -1)
[ -n "$TID" ] || TID=$(curl -s "$PX/containers/json?all=1&filters=%7B%22name%22%3A%5B%22vdev-ops-target%22%5D%7D" | sed -n 's/^\[{"Id":"\([0-9a-f]*\)".*/\1/p')
p() { # want method url [data]
  code=$(curl -s --path-as-is -o /dev/null -w '%{http_code}' -X "$2" "$3" ${4:+-H "Content-Type: application/json" -d "$4"})
  [ "$code" = "$1" ] && echo "PASS $2 ${3#http://} -> $code" || echo "FAIL $2 ${3#http://} -> $code (want $1)"
}
r() { # want-http want-result json
  out=$(curl -s -w ' %{http_code}' -H "$T" -H "Content-Type: application/json" -d "$3" "$RC/v1/restart")
  code=${out##* }; res=$(echo "$out" | sed -n 's/.*"result": "\([a-z_]*\)".*/\1/p')
  [ "$code" = "$1" ] && [ "$res" = "$2" ] && echo "PASS restart $3 -> $code $res" || echo "FAIL restart $3 -> $out (want $1 $2)"
}
echo "--- proxy: allowed"
p 200 GET "$PX/_ping"
p 200 GET "$PX/v1.45/version"
p 200 GET "$PX/containers/json?all=1"
p 204 POST "$PX/containers/$TID/restart?t=1"
p 204 POST "$PX/v1.45/containers/vdev-ops-target/restart?t=1"
echo "--- proxy: refused"
p 403 GET "$PX/containers/$TID/json"
p 403 GET "$PX/containers/$TID/logs?stdout=1"
p 403 GET "$PX/containers/$TID/top"
p 403 POST "$PX/containers/$TID/stop"
p 403 POST "$PX/containers/$TID/kill"
p 403 POST "$PX/containers/$TID/start"
p 403 POST "$PX/containers/$TID/pause"
p 403 POST "$PX/containers/$TID/update" '{"Memory":1}'
p 403 DELETE "$PX/containers/$TID?force=1"
p 403 POST "$PX/containers/$TID/exec" '{"Cmd":["id"]}'
p 403 POST "$PX/containers/create" '{"Image":"busybox:1.37"}'
p 403 POST "$PX/containers/$TID/restart" '{"x":1}'
p 403 POST "$PX/containers/..%2F..%2Fimages%2Fcreate/restart"
p 403 POST "$PX/containers/x/../../images/create/restart"
p 403 GET "$PX/images/json"
p 403 POST "$PX/images/create?fromImage=busybox"
p 403 GET "$PX/volumes"
p 403 GET "$PX/networks"
p 403 GET "$PX/info"
p 403 GET "$PX/events"
p 403 POST "$PX/build"
p 403 PUT "$PX/containers/$TID/archive?path=/tmp"
p 403 POST "$PX/swarm/init" '{}'
echo "--- recovery: authentication"
p 200 GET "$RC/health"
p 401 GET "$RC/v1/status"
code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer wrong" "$RC/v1/status")
[ "$code" = 401 ] && echo "PASS wrong token -> 401" || echo "FAIL wrong token -> $code"
st=$(curl -s -H "$T" "$RC/v1/status")
echo "$st" | grep -q '"service": "dummy"' && echo "PASS status lists the project's containers" || echo "FAIL status: $st"
echo "$st" | grep -q 'Env' && echo "FAIL status leaks Env" || echo "PASS status carries no environment"
echo "--- recovery: policy"
r 200 restarted '{"service":"dummy","reason":"test 1"}'
r 200 restarted '{"service":"dummy","reason":"test 2"}'
r 200 restarted '{"service":"dummy","reason":"test 3"}'
r 409 rate_limited '{"service":"dummy","reason":"test 4: hourly cap"}'
r 200 restarted '{"service":"dummy","reason":"manual","requested_by":"admin:e2e"}'
r 403 refused '{"service":"postgres","reason":"auto"}'
r 403 refused '{"service":"postgres","reason":"manual, not confirmed","requested_by":"admin:e2e"}'
r 200 restarted '{"service":"postgres","reason":"manual, confirmed","requested_by":"admin:e2e","allow_protected":true}'
r 403 refused '{"service":"grafana","reason":"not on this allowlist"}'
r 403 refused '{"service":"recovery-proxy","reason":"never"}'
r 403 refused '{"service":"socket-proxy","reason":"never","requested_by":"admin:e2e","allow_protected":true}'
r 400 refused '{"service":"../etc","reason":"bad name"}'
r 404 not_found '{"service":"other","reason":"allowlisted, but in another compose project"}'
echo "$st" | grep -q 'vdev-ops-other' && echo "FAIL status shows another project's container" || echo "PASS status shows only its own project"
acts=$(curl -s -H "$T" "$RC/v1/actions")
n=$(echo "$acts" | grep -o '"result"' | wc -l)
[ "$n" -ge 12 ] && echo "PASS every request recorded ($n actions)" || echo "FAIL actions recorded: $n"
PROBE
probe() {
  docker run --rm --name $P-client --network $NET -e TOKEN="$TOKEN" -v "/tmp/$P-probe.sh:/probe.sh:ro" \
    --entrypoint sh curlimages/curl:8.17.0 "$@"
}
out=$(probe /probe.sh 2>&1)
echo "$out"
fails=$((fails + $(echo "$out" | grep -c '^FAIL')))

echo "--- recovery: limits survive a restart of the recovery service"
docker rm -f $P-recovery >/dev/null
start_recovery
sleep 3
out=$(probe -c 'curl -s -w " %{http_code}" -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d "{\"service\":\"dummy\",\"reason\":\"after restart\"}" http://vdev-ops-recovery:8000/v1/restart' 2>&1)
if echo "$out" | grep -q '"rate_limited".* 409$'; then echo "PASS still rate limited after restart"; else echo "FAIL after restart: $out"; fails=$((fails + 1)); fi
rm -f "/tmp/$P-probe.sh"

if (( fails )); then echo "RESULT: $fails FAILED"; exit 1; fi
echo "RESULT: ALL PASSED"
