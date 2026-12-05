#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Point-in-time recovery for Virelo's PostgreSQL. Runs INSIDE the postgres image (mounted as
# /usr/local/bin/virelo-pitr); backup.sh and restore.sh call it through docker compose, and
# infrastructure/tests/pitr.sh through plain docker. See docs/BACKUP_AND_RESTORE.md#point-in-time-recovery.
#
# /pitr is $VIRELO_DATA_DIR/backups/pitr:  enabled (marker), wal/*.gz (archive-wal.sh), base/<UTC stamp>/
#
#   virelo-pitr init               root, at container start: create /pitr/{wal,base} owned by postgres
#   virelo-pitr enable             start keeping WAL (archive-wal.sh discards it until then)
#   virelo-pitr disable            stop keeping WAL and delete the archive and the base backups
#   virelo-pitr base               server running: take a base backup (as postgres)
#   virelo-pitr prune DAYS         delete base backups and WAL no longer needed to restore the last DAYS days
#   virelo-pitr list               the base backups and how far the WAL archive reaches
#   virelo-pitr pick EPOCH         name of the newest base backup that finished at or before EPOCH
#   virelo-pitr prepare BASE TARGET  root, server stopped: move $PGDATA aside and set it up to recover from
#                                  BASE to TARGET (epoch seconds, or "end" for all archived WAL); prints the
#                                  path of the old data directory
#   virelo-pitr finish             server promoted: remove the recovery settings again
set -euo pipefail

P=/pitr
die() { echo "virelo-pitr: $*" >&2; exit 1; }
field() { sed -n "s/^$2=//p" "$1/info" 2>/dev/null; } # field <base-dir> <key>
bases() { # complete base backups, oldest first
  for d in "$P"/base/*/; do
    d=${d%/}
    [ -f "$d/info" ] && [ -f "$d/base.tar.gz" ] && basename "$d"
  done 2>/dev/null | sort
}
utc() { date -u -d "@$1" '+%Y-%m-%d %H:%M:%S UTC'; }
psql_() { psql -v ON_ERROR_STOP=1 -X -At -U "${POSTGRES_USER:-postgres}" -d postgres "$@"; }

cmd=${1:-}
[ $# -gt 0 ] && shift
case $cmd in
  init)
    mkdir -p "$P/wal" "$P/base"
    chown postgres:postgres "$P" "$P/wal" "$P/base"
    chmod 700 "$P" "$P/wal" "$P/base"
    ;;
  enable)
    mkdir -p "$P/wal" "$P/base"
    touch "$P/enabled"
    ;;
  disable)
    rm -f "$P/enabled"
    rm -rf "${P:?}/wal/"* "${P:?}/base/"*
    ;;
  base)
    [ -f "$P/enabled" ] || die "not enabled (virelo-pitr enable first)"
    ts=$(date -u +%Y%m%dT%H%M%SZ)
    dir=$P/base/$ts
    rm -rf "$dir.partial"
    started=$(date -u +%s)
    # -X none: the WAL comes from the archive. With archiving on, the server waits until the WAL the backup
    # needs has been archived before pg_basebackup returns.
    pg_basebackup -U "${POSTGRES_USER:-postgres}" -D "$dir.partial" -Ft -z -X none --checkpoint=fast \
      --label "virelo-$ts"
    start_wal=$(tar -xzOf "$dir.partial/base.tar.gz" backup_label | sed -n 's/^START WAL LOCATION: .*(file \([0-9A-F]*\))$/\1/p')
    [ -n "$start_wal" ] || die "could not read the start WAL file from backup_label"
    printf 'started_at=%s\nfinished_at=%s\nstart_wal=%s\n' "$started" "$(date -u +%s)" "$start_wal" >"$dir.partial/info"
    mv "$dir.partial" "$dir"
    echo "$ts"
    ;;
  prune)
    days=${1:?usage: prune DAYS}
    case $days in *[!0-9]*|'') die "DAYS must be a whole number" ;; esac
    cutoff=$(( $(date -u +%s) - days * 86400 ))
    all=$(bases)
    [ -n "$all" ] || exit 0
    # Keep every base backup that finished inside the window, plus the newest one before it (needed to restore
    # to the start of the window). The newest base backup is always kept.
    keep_from=""
    for b in $all; do
      f=$(field "$P/base/$b" finished_at)
      if [ "$f" -lt "$cutoff" ]; then keep_from=$b; fi
    done
    for b in $all; do
      if [[ -n $keep_from && $b < "$keep_from" ]]; then rm -rf "${P:?}/base/$b"; echo "removed base backup $b"; fi
    done
    oldest=$(bases | head -n 1)
    pg_archivecleanup -x .gz "$P/wal" "$(field "$P/base/$oldest" start_wal)"
    find "$P/base" -maxdepth 1 -name '*.partial' -mmin +1440 -exec rm -rf {} +
    find "$P/wal" -maxdepth 1 -name '*.tmp' -mmin +60 -delete
    ;;
  list)
    for b in $(bases); do
      echo "base $b finished $(utc "$(field "$P/base/$b" finished_at)") ($(du -sh "$P/base/$b" | cut -f1))"
    done
    last=$(find "$P/wal" -maxdepth 1 -name '*.gz' -printf '%T@\n' 2>/dev/null | sort -n | tail -n 1)
    if [ -n "$last" ]; then
      n=$(find "$P/wal" -maxdepth 1 -name '*.gz' | wc -l)
      echo "wal archived up to $(utc "${last%.*}") ($n files, $(du -sh "$P/wal" | cut -f1))"
    else
      echo "wal none archived"
    fi
    [ -f "$P/enabled" ] && echo "enabled yes" || echo "enabled no"
    ;;
  pick)
    target=${1:?usage: pick EPOCH}
    found=""
    for b in $(bases); do
      [ "$(field "$P/base/$b" finished_at)" -le "$target" ] && found=$b
    done
    [ -n "$found" ] || die "no base backup finished before $(utc "$target")"
    echo "$found"
    ;;
  prepare)
    base=${1:?usage: prepare BASE TARGET}
    target=${2:?usage: prepare BASE TARGET}
    [ -f "$P/base/$base/base.tar.gz" ] || die "no base backup $base"
    : "${PGDATA:?PGDATA is not set}"
    aside=""
    if [ -e "$PGDATA" ]; then
      aside=$PGDATA.before-pitr-$(date -u +%Y%m%dT%H%M%SZ)
      mv "$PGDATA" "$aside"
    fi
    mkdir -p "$PGDATA"
    tar -xzf "$P/base/$base/base.tar.gz" -C "$PGDATA"
    mkdir -p "$PGDATA/pg_wal"
    {
      echo "restore_command = 'gzip -dc /pitr/wal/%f.gz > %p'"
      if [ "$target" != end ]; then
        echo "recovery_target_time = '$(date -u -d "@$target" '+%Y-%m-%d %H:%M:%S+00')'"
        echo "recovery_target_action = 'promote'"
      fi
    } >>"$PGDATA/postgresql.auto.conf"
    touch "$PGDATA/recovery.signal"
    chown -R postgres:postgres "$PGDATA"
    chmod 700 "$PGDATA"
    echo "${aside:-none}"
    ;;
  finish)
    psql_ -c "ALTER SYSTEM RESET restore_command" -c "ALTER SYSTEM RESET recovery_target_time" \
      -c "ALTER SYSTEM RESET recovery_target_action" -c "SELECT pg_reload_conf()" >/dev/null
    ;;
  *)
    sed -n '3,22p' "$0" | sed 's/^# \{0,1\}//'
    [ -z "$cmd" ] || exit 2
    ;;
esac
