#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# PostgreSQL archive_command for point-in-time recovery: archive-wal.sh %p %f
#
# Copies one finished WAL file, gzip-compressed, to /pitr/wal (a bind mount of
# $VIRELO_DATA_DIR/backups/pitr). Until backup.sh has taken a base backup (/pitr/enabled exists), WAL is not
# kept: it is useless without a base backup and would only fill the disk. Exit 0 means "archived" to
# PostgreSQL, which then recycles the file; anything else makes it retry.
set -eu
src=$1 name=$2
[ -f /pitr/enabled ] || exit 0
dst=/pitr/wal/$name.gz
if [ -f "$dst" ]; then
  # Already archived (the server stopped between the copy and recording it): fine if it is the same file.
  if gzip -dc "$dst" | cmp -s - "$src"; then exit 0; fi
  echo "archive-wal: $dst exists with different content" >&2
  exit 1
fi
gzip -1 -c "$src" >"$dst.tmp"
sync "$dst.tmp"
mv "$dst.tmp" "$dst"
