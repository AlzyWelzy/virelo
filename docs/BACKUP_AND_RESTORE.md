# Backup and restore

Virelo backs up to an encrypted, deduplicated [restic](https://restic.net/)
repository **on the same machine**. That protects you against mistakes and
bad updates. It does **not** protect you against losing the disk or the
server. For that, set up an [off-site copy](#off-site-copies): every backup
run then also copies its snapshots to a second restic repository somewhere
else (SFTP, S3-compatible storage, Backblaze B2, a restic REST server, or
anything rclone reaches). It is off until you configure it.

Between snapshots, PostgreSQL also archives every change continuously, so the
**databases** can be rolled back to any moment of the last three days, to the
minute: see [point-in-time recovery](#point-in-time-recovery).

Losing the whole server is covered in
[DISASTER_RECOVERY.md](DISASTER_RECOVERY.md). The short version of the
commands is in [operations.md](operations.md#backups).

## The commands

```sh
sudo ./backup.sh                  # back up now
sudo ./backup.sh --list           # list snapshots
sudo ./backup.sh --verify         # restore the latest snapshot's databases into a throwaway Postgres and compare
sudo ./backup.sh --verify-pitr    # replay the newest base backup and all archived changes into a throwaway Postgres
sudo ./backup.sh --pitr-list      # base backups and archived changes kept for point-in-time recovery
sudo ./backup.sh --install-timer  # daily backup at about 03:30 (systemd timer virelo-backup.timer)
sudo ./backup.sh --remove-timer   # stop the daily backup
sudo ./backup.sh --offsite-setup <repo>  # copy every snapshot to an off-site restic repository from now on
sudo ./backup.sh --offsite-list   # list the off-site snapshots
sudo ./backup.sh --verify --offsite      # like --verify, from the latest OFF-SITE snapshot
sudo ./backup.sh --offsite-remove # stop copying off-site (asks you to type REMOVE; --yes without a terminal)
./backup.sh --help                # these options (no root needed)

sudo ./restore.sh --list          # list snapshots (the "Host" column says which machine made each)
sudo ./restore.sh latest          # restore THIS machine's newest snapshot (asks you to type RESTORE)
sudo ./restore.sh latest --host old-server  # restore the newest snapshot another machine made
sudo ./restore.sh 1a2b3c4d        # restore a specific snapshot
sudo ./restore.sh --yes 1a2b3c4d  # ... without asking (--yes / -y may come before or after the snapshot)
sudo ./restore.sh --offsite --list   # list the off-site snapshots
sudo ./restore.sh --offsite latest   # restore from the off-site copy
sudo ./restore.sh --pitr-list     # how far back the databases can be rolled back
sudo ./restore.sh --pitr "2026-12-05 14:04 UTC"  # roll the DATABASES back to that moment
```

`backup.sh` takes one option at a time (plus `--yes` after `--offsite-remove`). All of them except `--help`
need root.

`latest` always means the newest snapshot **made on this machine** (its host name, as `hostname` prints it).
A repository can hold several machines' backups, a shared off-site one for example, and a restore must never
quietly bring back another machine's data. On a new machine, which has no snapshots of its own, `restore.sh
latest` stops and lists the hosts it found; pick yours with `--host NAME`, or give a snapshot ID from
`--list`. `backup.sh --verify` checks this machine's newest snapshot in the same way.

## What a snapshot contains

| Included | Path | Notes |
| --- | --- | --- |
| Application database `virelo` | dumped with `pg_dump -Fc` | Users, workspaces, conversations, runs, jobs, knowledge base, settings, audit log, the encrypted email and TOTP secrets |
| Temporal databases `temporal`, `temporal_visibility` | dumped the same way | Workflow history, including runs and jobs in flight |
| A manifest | `backups/staging/manifest.json` | The Virelo version (`git describe` of the checkout, also from the root-run timer; else the release tag) and the time of the backup |
| Configuration | `/srv/virelo/config/` | `virelo.env` (all generated passwords), `llm.env`, `seaweedfs-s3.json` |
| Secrets | `/srv/virelo/secrets/` | `master.key` (and any rotated `master.key.<n>`), `hf_token`. **Not** `restic.password`. |
| Object storage | `/srv/virelo/objects/` | Uploaded files |
| Grafana | `/srv/virelo/data/grafana/` | Dashboards and Grafana's own database |

Each database is dumped consistently on its own. The three dumps are taken
one after another, not at a single instant, and the files are copied while
the stack keeps running.

## What is not backed up

| Not included | Why / what to do |
| --- | --- |
| Model weights (`/srv/virelo/models/`) | Re-downloadable. `install.sh` downloads the default models again; others with `virelo-cli models pull` or **Admin → Models**. Plan the download time and bandwidth into a recovery. |
| The restic password (`secrets/restic.password`) | A backup cannot contain its own key. Keep a copy off the machine. |
| Valkey (`data/valkey/`) | Only rate-limit counters. |
| Metrics and logs (`data/prometheus/`, `data/loki/`) | Lost on restore to a new machine. |
| Container images, Docker configuration, systemd units | Recreated by `install.sh`. |
| The Virelo checkout | It is a git clone; the manifest records which version made the snapshot. |
| Your tunnel or reverse proxy (for example `/etc/cloudflared/`) and TLS certificates | Not part of Virelo. Back them up yourself, or be ready to recreate them. |
| Database changes since the last snapshot | Not in the snapshot. On the same machine, [point-in-time recovery](#point-in-time-recovery) covers them (at most about 5 minutes are at risk). After losing the machine, anything written after the last off-site copy is lost. |

## Where backups live, and the secrets you need

| File | Where | Needed for |
| --- | --- | --- |
| restic repository | `/srv/virelo/backups/restic/` | Everything |
| `restic.password` | `/srv/virelo/secrets/restic.password` (root, mode 0600; `backup.sh` creates it on first use) | Reading the repository at all. **Without it, the backups are useless.** |
| `master.key` | `/srv/virelo/secrets/master.key` (inside each snapshot) | Decrypting the TOTP secrets and stored email credentials in the database |
| `virelo.env` | `/srv/virelo/config/virelo.env` (inside each snapshot) | The database, object storage and session passwords that match the restored data |

`master.key` and `virelo.env` are inside every snapshot, so the repository
plus `restic.password` is enough to recover. Keeping a separate, offline
copy of all three files is cheap insurance against a damaged repository.
Store them like any other root credential: a password manager or an
encrypted offline medium, never in a git repository or a ticket.

## The daily timer

`install.sh` enables `virelo-backup.timer`. It runs `backup.sh` every day
at 03:30 plus a random delay of up to 30 minutes, at low CPU and I/O
priority. If the machine was off at that time, it runs at the next boot.

```sh
systemctl list-timers virelo-backup.timer      # next and last run
sudo journalctl -u virelo-backup               # output of past runs
```

Each run:

1. dumps the three databases into `/srv/virelo/backups/staging/`;
2. writes a snapshot tagged `virelo`;
3. applies the retention policy: **7 daily, 4 weekly and 6 monthly**
   snapshots, plus the last 3 rollback points `update.sh` takes (tagged
   `pre-update`, so a second backup the same day cannot prune them), and
   prunes the rest;
4. runs `restic check`, and warns if it reports problems;
5. on success, touches `/srv/virelo/backups/last-success`;
6. takes a base backup for [point-in-time recovery](#point-in-time-recovery)
   and prunes what is no longer needed. If that fails, the run exits with
   status 4 after finishing everything else, and it is retried on the next
   run;
7. with an off-site repository configured, copies the snapshots there (see
   below). If that fails, the run exits with status 3, so the timer unit
   shows as failed, and the copy is retried on the next run. `update.sh`
   treats status 3 as a warning and carries on; any other failure stops it.

Only one backup runs at a time: a second `backup.sh` started while one is
running (for example by the timer) stops at once with a message
(`/srv/virelo/backups/.lock`).

`doctor.sh` warns when the last successful backup is more than 36 hours old,
or when there has been none. It also warns when the last off-site copy is
more than 36 hours old, and reminds you when there is no off-site copy.

A backup needs the stack running: it dumps the databases from the `postgres`
container. With the stack stopped, `backup.sh` fails at the first `pg_dump`.

## Off-site copies

`backup.sh --offsite-setup <repository>` adds a second restic repository.
From then on, every backup run copies the snapshots the off-site repository
does not have yet (`restic copy`), applies the same retention there, and runs
`restic check` on it. The off-site repository has **its own password**, so a
leaked local password does not open it, and the other way round. The
repository is encrypted, so it can sit on storage you do not fully trust.

Repositories use restic's syntax:

| Backend | Example |
| --- | --- |
| SFTP (a NAS, another server) | `sftp:backup@nas.example.org:/srv/backups/virelo` |
| S3 and S3-compatible (AWS, MinIO, Garage, Wasabi, Cloudflare R2, ...) | `s3:https://s3.eu-central-1.amazonaws.com/my-bucket/virelo` |
| Backblaze B2 | `b2:my-bucket:virelo` |
| restic REST server | `rest:https://backup.example.org:8000/virelo` |
| rclone (anything rclone supports) | `rclone:myremote:virelo` |

Setting it up:

1. Run `sudo ./backup.sh --offsite-setup <repository>`. It writes
   `/srv/virelo/secrets/backup-offsite.env` and generates
   `/srv/virelo/secrets/restic-offsite.password` (both root, mode 600).
2. If the backend needs credentials, add them to `backup-offsite.env`, one
   `KEY=VALUE` per line: `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` for
   S3, `B2_ACCOUNT_ID` and `B2_ACCOUNT_KEY` for B2, `RESTIC_REST_USERNAME` and
   `RESTIC_REST_PASSWORD` for a REST server. The file is read as data, never
   run as a script, and only restic's own variables are accepted. SFTP uses
   root's SSH key and `~/.ssh/config`: check `sudo ssh <host>` works first.
3. Run `--offsite-setup` again if step 1 could not initialise the repository
   for lack of credentials. Then run `sudo ./backup.sh` once to copy the
   existing snapshots, and `sudo ./backup.sh --verify --offsite` to prove the
   copy restores.
4. **Copy `backup-offsite.env` and `restic-offsite.password` off the
   machine** (a password manager is fine). They are never part of a
   snapshot, because a snapshot must not hold the keys to its own off-site
   copy. Without them, the off-site copy cannot be read.

Removing the off-site copy (`--offsite-remove`) deletes `backup-offsite.env`, so it asks you to type REMOVE
first; in a script, add `--yes`.

To restore from the off-site copy, for example on a new machine (use `latest --host <old machine's name>` or a
snapshot ID there: the new machine has no snapshots of its own), see
[DISASTER_RECOVERY.md](DISASTER_RECOVERY.md). `uninstall.sh --purge-data`
keeps both files, and never touches the off-site repository.

### Copying by hand instead

If you prefer your own tooling, copy the whole repository directory while no
backup is running, for example an hour or more after the 03:30 timer:

```sh
sudo rsync -a --delete /srv/virelo/backups/restic/ backup@backup.example.org:/backups/virelo-restic/
```

Whatever you use:

- copy `restic.password` to a different place than the repository copy;
- schedule the copy, and check it runs (a copy you forgot is the usual way
  this fails);
- test a restore from the off-site copy now and then.

## Test your backups

```sh
sudo ./backup.sh --verify
```

This extracts the database dumps of the latest snapshot, restores them into
a temporary Postgres container that has no network, and prints the number of
users, conversations and messages in the restored copy next to the live
numbers. The container and extracted files are removed afterwards; live data
is not touched. Small differences are normal if people used Virelo since the
snapshot.

`--verify` checks only the database dumps. It does not check the files in
the snapshot. The weekly restore test (`virelo-backup-verify.timer`, enabled
with `--install-timer`) runs `--verify`, then the same for the off-site copy
if there is one, then `--verify-pitr`, and touches
`/srv/virelo/backups/last-verify-success` when all pass.

## Restore on the same machine

Use this after a mistake or a bad update.

1. Pick a snapshot:

   ```sh
   sudo ./restore.sh --list
   ```

   Each line shows the snapshot ID, its time and the machine that made it.
   `latest` means this machine's newest (`latest --host NAME`: another
   machine's); make sure it is the one you want (the daily timer may have run after the
   problem started).

2. Check the code version. The manifest says which Virelo version made the
   snapshot:

   ```sh
   sudo restic -r /srv/virelo/backups/restic --password-file /srv/virelo/secrets/restic.password \
     dump <snapshot-id> /srv/virelo/backups/staging/manifest.json
   ```

   The checked-out code must be the same version or newer. Newer code is
   fine: its `migrate` job upgrades the restored database. Older code cannot
   use a database that newer migrations have changed. When rolling back an
   update, follow [UPGRADE_GUIDE.md](UPGRADE_GUIDE.md#rolling-back) instead.

3. Restore:

   ```sh
   sudo ./restore.sh <snapshot-id>
   ```

   Type `RESTORE` when asked. `restore.sh`:

   1. extracts the snapshot into a temporary directory under
      `/srv/virelo/backups/`;
   2. stops `web`, `admin`, `api`, `worker`, `temporal-ui`, `temporal`,
      `grafana` and `seaweedfs`;
   3. replaces `config/`, `secrets/` (keeping the current
      `restic.password`), `objects/` and Grafana's data with the snapshot's
      copies (`rsync --delete`: files that are not in the snapshot are
      removed), then puts back this machine's hardware and image settings
      in `virelo.env` (CPU/GPU mode, GPU assignment, embeddings image,
      ComfyUI reserve, HTTP port, data directory, `VIRELO_IMAGE_TAG`), so a
      snapshot from another machine does not change them;
   4. starts `postgres` and, for each database, drops it, creates it empty
      and restores the dump;
   5. sets the passwords of the `virelo` and `virelo_app` database roles to
      the ones in the restored `virelo.env` (role passwords live in the
      Postgres cluster, not in the dumps; on a new machine they would
      otherwise differ);
   6. starts the whole stack with `stack.sh up`; the `migrate` job
      re-applies extensions and grants.

   On a new machine, run `sudo ./install.sh` first, then restore
   ([DISASTER_RECOVERY.md](DISASTER_RECOVERY.md)).

4. Check:

   ```sh
   ./doctor.sh
   ```

   Then sign in, including the TOTP step (this proves `master.key` matches
   the database), and open **Admin → Email** to see the stored settings.

**Everything written after the snapshot is lost**: accounts, messages,
uploaded files and settings. There is no way to restore only one user,
workspace or conversation with the scripts.

Status: verified on the reference server (2026-12-13): a full `restore.sh latest`
on the live installation (87 s; a change made after the backup was undone and
everything else matched), and the live backup restored onto a new machine
([IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md)). Try it on a test
machine before you need it.

## Point-in-time recovery

Snapshots are daily. To undo a mistake made at 14:05 (a deleted workspace, a
bad bulk change, a broken migration), you can roll the databases back to
14:04 instead of to last night.

**How it works.** PostgreSQL archives every finished WAL file (its log of
changes), compressed, into `/srv/virelo/backups/pitr/wal/`, at least every 5
minutes (`archive_timeout`). Each `backup.sh` run also takes a base backup
(a copy of the whole database cluster, `pg_basebackup`) into
`/srv/virelo/backups/pitr/base/`. A restore extracts the newest base backup
from before the chosen moment and replays the archived changes up to it.
Archiving starts with the first `backup.sh` run after installing or
updating; until then nothing is kept.

```sh
sudo ./restore.sh --pitr-list
# base 20261205T033512Z finished 2026-12-05 03:35:19 UTC (49M)
# wal archived up to 2026-12-05 17:25:02 UTC (212 files, 41M)
sudo ./restore.sh --pitr "2026-12-05 14:04 UTC"     # or "2026-12-05T19:34:00+05:30"
```

Without a time zone, the time is read as the server's local time; give one
to be sure. Type `RESTORE` when asked (`--yes` skips the question).
`restore.sh --pitr`:

1. forces PostgreSQL to archive the current WAL file, so changes up to the
   last second are included;
2. picks the newest base backup that finished before the chosen moment;
3. stops `web`, `admin`, `api`, `worker`, `temporal-ui`, `temporal`,
   `grafana` and `postgres`;
4. moves the current database directory aside (to
   `/srv/virelo/data/postgres/19/docker.before-pitr-<time>`), extracts the
   base backup in its place and configures recovery to the chosen moment;
5. starts `postgres`, waits until it has replayed the changes and switched
   to normal operation, and removes the recovery settings;
6. starts the whole stack.

Afterwards, run `sudo ./backup.sh` for a fresh base backup, and when you are
sure everything is right, delete the old directory it printed
(`sudo rm -rf /srv/virelo/data/postgres/19/docker.before-pitr-...`). Until
then you can go back: stop `postgres` and move that directory back.

What it does **not** do:

- It rolls back **all** databases (Virelo's and Temporal's) together, not one
  user or workspace.
- Files in object storage (uploads, generated images, audio and video),
  configuration and secrets stay as they are. Files uploaded after the
  chosen moment remain in storage, unused. Files deleted after it are not
  brought back, so a restored row can point to a file that no longer exists.
  For a full rollback of files too, restore a snapshot instead.
- It needs this machine's archive. The archive and base backups are not in
  the snapshots and not copied off-site, so they do not help after losing
  the disk or the server.

**Retention and space.** `backup.sh` keeps what is needed to restore to any
moment of the last `VIRELO_PITR_KEEP_DAYS` days (default 3, in
`virelo.env`): the base backups from that period plus the one before it, and
the WAL files since the oldest of them. On the reference server the base
backup is about 50 MB and the archive grows by roughly the amount of data
written each day. If backups stop, the archive keeps growing until the next
one; `doctor.sh` warns when the newest base backup is more than 36 hours old,
when nothing has been archived for 30 minutes, and when archiving fails.

**Turning it off.** Set `VIRELO_PITR=false` in `virelo.env`; the next
`backup.sh` deletes the archive and the base backups, and PostgreSQL stops
keeping WAL.

**Tests.** `sudo ./backup.sh --verify-pitr` (also part of the weekly restore
test) replays the newest base backup and every archived change into a
throwaway database without network and compares it with the live one.
`infrastructure/tests/pitr.sh` runs the whole cycle (archive, base backup, a
"mistake", recovery to the moment before it, replay to the end, pruning)
against throwaway containers; it needs Docker but not root or a stack.

## Before you uninstall

`sudo ./uninstall.sh --purge-data` keeps `/srv/virelo/backups/`,
`/srv/virelo/models/` and the backup password
`/srv/virelo/secrets/restic.password` (without it the kept backups could not
be read), and deletes everything else, including the other secrets. Copy the
password off the machine anyway. `--purge-everything` deletes the backups and
the password too.
