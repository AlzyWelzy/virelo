# Backup and restore

Virelo backs up to an encrypted, deduplicated [restic](https://restic.net/)
repository **on the same machine**. That protects you against mistakes and
bad updates. It does **not** protect you against losing the disk or the
server: for that you must copy the repository and its password somewhere
else yourself. Off-site backups are not built into Virelo.

Losing the whole server is covered in
[DISASTER_RECOVERY.md](DISASTER_RECOVERY.md). The short version of the
commands is in [operations.md](operations.md#backups).

## The commands

```sh
sudo ./backup.sh                  # back up now
sudo ./backup.sh --list           # list snapshots
sudo ./backup.sh --verify         # restore the latest snapshot's databases into a throwaway Postgres and compare
sudo ./backup.sh --install-timer  # daily backup at about 03:30 (systemd timer virelo-backup.timer)
sudo ./backup.sh --remove-timer   # stop the daily backup

sudo ./restore.sh --list          # list snapshots
sudo ./restore.sh latest          # restore the newest snapshot (asks you to type RESTORE)
sudo ./restore.sh 1a2b3c4d        # restore a specific snapshot
sudo ./restore.sh --yes 1a2b3c4d  # ... without asking (--yes / -y may come before or after the snapshot)
```

`backup.sh` takes one option at a time. All of these need root.

## What a snapshot contains

| Included | Path | Notes |
| --- | --- | --- |
| Application database `virelo` | dumped with `pg_dump -Fc` | Users, workspaces, conversations, runs, jobs, knowledge base, settings, audit log, the encrypted email and TOTP secrets |
| Temporal databases `temporal`, `temporal_visibility` | dumped the same way | Workflow history, including runs and jobs in flight |
| A manifest | `backups/staging/manifest.json` | The Virelo version (`git describe`) and the time of the backup |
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
| Database changes since the last snapshot | There is no continuous archiving. Anything written after the last backup is lost when you restore. |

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
   snapshots, and prunes the rest;
4. runs `restic check`, and warns if it reports problems;
5. on success, touches `/srv/virelo/backups/last-success`.

`doctor.sh` warns when the last successful backup is more than 36 hours old,
or when there has been none.

A backup needs the stack running: it dumps the databases from the `postgres`
container. With the stack stopped, `backup.sh` fails at the first `pg_dump`.

## Copy backups off the machine

This is your job; Virelo does not do it. The repository is encrypted, so
the copy can sit on storage you do not fully trust, as long as the password
is kept elsewhere.

Copy the whole repository directory while no backup is running, for example
an hour or more after the 03:30 timer:

```sh
sudo rsync -a --delete /srv/virelo/backups/restic/ backup@backup.example.org:/backups/virelo-restic/
```

Or use restic's own `copy` command to another restic repository (see the
restic documentation). Whatever you use:

- copy `restic.password` to a different place than the repository copy;
- schedule the copy, and check it runs (a copy you forgot is the usual way
  this fails);
- test a restore from the off-site copy now and then (see
  [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md)).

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
the snapshot or the off-site copy. Restoring automatically once a week is
planned, not built: run `--verify` yourself on a schedule you choose.

## Restore on the same machine

Use this after a mistake or a bad update.

1. Pick a snapshot:

   ```sh
   sudo ./restore.sh --list
   ```

   Each line shows the snapshot ID and its time. `latest` means the newest;
   make sure it is the one you want (the daily timer may have run after the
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

Status: the database part of the restore is exercised by `--verify`; a full
`restore.sh` on a live installation is **not verified** yet
([IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md)). Try it on a test
machine before you need it.

## Before you uninstall

`sudo ./uninstall.sh --purge-data` keeps `/srv/virelo/backups/`,
`/srv/virelo/models/` and the backup password
`/srv/virelo/secrets/restic.password` (without it the kept backups could not
be read), and deletes everything else, including the other secrets. Copy the
password off the machine anyway. `--purge-everything` deletes the backups and
the password too.
