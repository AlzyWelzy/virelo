#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Point-in-time recovery, end to end, against throwaway containers (no stack, no root; needs docker):
# the same archive command, base backup, restore preparation and finish steps that backup.sh and restore.sh
# use (infrastructure/postgres/pitr.sh), with the stack's PostgreSQL image.
#
#   infrastructure/tests/pitr.sh
#
# 1. A database with WAL archiving; rows 1-100, a base backup, rows 101-200, time T, rows 201-300 and a
#    "mistake" (rows below 50 deleted).
# 2. Recover a copy to the end of the archive (as the weekly restore test does): rows 50-300.
# 3. Recover to T: exactly rows 1-200 must be there, and the server must accept writes afterwards.
# 4. Pruning keeps the newest base backup and the WAL it needs.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
IMG=${PITR_TEST_IMAGE:-$(grep -m1 -o 'pgvector/pgvector:[^ "]*' "$ROOT/compose.yaml")}
ID=virelo-pitr-test-$$
DATA=$ID-data DATA2=$ID-data2 ARCHIVE=$ID-archive
PASS=0
ok() { echo "  ok  $*"; PASS=$((PASS + 1)); }
die() { echo "FAIL: $*" >&2; docker logs --tail 30 "$ID" 2>&1 | sed 's/^/    pg: /' >&2 || true; exit 1; }
cleanup() {
  docker rm -f "$ID" "$ID-2" >/dev/null 2>&1 || true
  docker volume rm "$DATA" "$DATA2" "$ARCHIVE" >/dev/null 2>&1 || true
}
trap cleanup EXIT

mounts=(-v "$ROOT/infrastructure/postgres/pitr.sh:/usr/local/bin/virelo-pitr:ro"
  -v "$ROOT/infrastructure/postgres/archive-wal.sh:/usr/local/bin/virelo-archive-wal:ro")
# max_connections above the default, as on a real install: the replay copy must cope with that.
pg_args=(postgres -c wal_level=replica -c archive_mode=on -c "archive_command=virelo-archive-wal %p %f"
  -c archive_timeout=60 -c max_connections=300)
start_pg() { # start_pg NAME DATA-VOLUME [ro]
  docker run -d --name "$1" --network none -e POSTGRES_USER=virelo -e POSTGRES_PASSWORD=test \
    -v "$2:/var/lib/postgresql" -v "$ARCHIVE:/pitr${3:+:ro}" "${mounts[@]}" \
    --entrypoint sh "$IMG" -c '[ -w /pitr ] && virelo-pitr init; exec docker-entrypoint.sh "$@"' virelo-pg "${pg_args[@]}" \
    >/dev/null
}
sql() { docker exec -u postgres "$1" psql -X -q -v ON_ERROR_STOP=1 -At -U virelo -d virelo -c "$2"; }
wait_ready() { # wait_ready NAME: accepting connections and out of recovery
  for _ in $(seq 1 120); do
    [[ $(docker exec -u postgres "$1" psql -X -At -U virelo -d postgres -c "select pg_is_in_recovery()" 2>/dev/null) == f ]] && return 0
    [[ $(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null) == true ]] || die "$1 stopped"
    sleep 1
  done
  die "$1 did not become ready"
}
pitr() { local c=$1; shift; docker exec -u postgres "$c" virelo-pitr "$@"; }

echo "PITR test with $IMG"
docker volume create "$DATA" >/dev/null; docker volume create "$DATA2" >/dev/null; docker volume create "$ARCHIVE" >/dev/null

# --- 1. history
start_pg "$ID" "$DATA"
wait_ready "$ID"
sql "$ID" "select pg_switch_wal()" >/dev/null  # WAL from before 'enable' is discarded, not archived
pitr "$ID" enable
sql "$ID" "create table t (n int primary key); insert into t select generate_series(1, 100)"
base=$(pitr "$ID" base 2>/dev/null)
[[ $base =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || die "base backup name: $base"
ok "base backup $base"
sql "$ID" "insert into t select generate_series(101, 200)"
sleep 2; T=$(date -u +%s); sleep 2
sql "$ID" "insert into t select generate_series(201, 300); delete from t where n < 50"
sql "$ID" "select pg_switch_wal()" >/dev/null
for _ in $(seq 1 30); do  # wait until the segment with the mistake is archived
  [[ $(sql "$ID" "select last_archived_wal >= pg_walfile_name(pg_current_wal_lsn() - 1) from pg_stat_archiver") == t ]] && break
  sleep 1
done
[[ $(sql "$ID" "select failed_count from pg_stat_archiver") == 0 ]] || die "archive_command failed"
ok "WAL archived ($(sql "$ID" "select archived_count from pg_stat_archiver") files)"
[[ $(pitr "$ID" pick "$T") == "$base" ]] || die "pick did not choose $base"
if pitr "$ID" pick "$(( $(date -u +%s) - 3600 ))" 2>/dev/null; then die "pick accepted a time before any base backup"; fi
ok "pick chooses the base backup, refuses times before it"
pitr "$ID" list | grep -q '^enabled yes' || die "list: not enabled"

# --- 2. a copy to the end of the archive, read-only archive (the weekly restore test)
docker run --rm -v "$DATA2:/var/lib/postgresql" -v "$ARCHIVE:/pitr:ro" "${mounts[@]}" --entrypoint virelo-pitr "$IMG" prepare "$base" end >/dev/null
saved=("${pg_args[@]}"); pg_args=(postgres -c archive_mode=off -c hot_standby=off)  # as backup.sh --verify-pitr
start_pg "$ID-2" "$DATA2" ro
pg_args=("${saved[@]}")
wait_ready "$ID-2"
got=$(sql "$ID-2" "select count(*)||' '||min(n)||' '||max(n) from t")
[[ $got == "251 50 300" ]] || die "copy recovered to the end of the archive: $got (want 251 50 300)"
ok "copy recovered to the end of the archive: rows 50-300"
docker rm -f "$ID-2" >/dev/null

# --- 3. recover to T
docker stop -t 30 "$ID" >/dev/null
aside=$(docker run --rm -v "$DATA:/var/lib/postgresql" -v "$ARCHIVE:/pitr" "${mounts[@]}" --entrypoint virelo-pitr "$IMG" prepare "$base" "$T")
[[ $aside == /var/lib/postgresql/*/docker.before-pitr-* ]] || die "prepare: $aside"
docker start "$ID" >/dev/null
wait_ready "$ID"
got=$(sql "$ID" "select count(*)||' '||min(n)||' '||max(n) from t")
[[ $got == "200 1 200" ]] || die "after recovery to T: $got (want 200 1 200)"
ok "recovered to T: rows 1-200, the later rows and the deletion are gone"
docker logs "$ID" 2>&1 | grep -q "recovery stopping before" || die "no 'recovery stopping before' in the log"
pitr "$ID" finish
[[ $(sql "$ID" "show restore_command") == "" ]] || die "finish left restore_command set"
sql "$ID" "insert into t values (1000)"
ok "promoted: writable, recovery settings removed, old data kept at ${aside##*/}"

# --- 4. prune
pitr "$ID" prune 0 >/dev/null
[[ $(pitr "$ID" list | grep -c '^base ') == 1 ]] || die "prune removed the only base backup"
ok "prune keeps the newest base backup"
echo "PITR test passed ($PASS checks)"
