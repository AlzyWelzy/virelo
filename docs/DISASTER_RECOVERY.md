# Disaster recovery

What to do when the server, or the disk under `/srv/virelo`, is gone, and
what you must prepare **before** that happens. How backups work in detail:
[BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md).

> **Status: not verified.** The pieces are built and the database restore is
> exercised by `backup.sh --verify`, but a rebuild of a lost host from an
> off-site copy has not been tested end to end. Rehearse it on a spare
> machine or VM before you rely on it.

## Prepare now

Virelo's backups are local. If the machine is lost, so are they, unless you
copied them. Have these somewhere other than the server:

| Item | Where it lives on the server | Why |
| --- | --- | --- |
| A recent copy of the restic repository | `/srv/virelo/backups/restic/` | Your data |
| `restic.password` | `/srv/virelo/secrets/restic.password` | Without it the repository cannot be read. Not inside the snapshots. |
| `master.key` (recommended) | `/srv/virelo/secrets/master.key` | Inside every snapshot; a separate copy guards against a damaged repository |
| `virelo.env` (recommended) | `/srv/virelo/config/virelo.env` | Same |
| The `install.sh` flags you used | | `--public-url`, `--admin-email`, `--cpu-only`, `--hf-token-file` |
| Your tunnel or reverse-proxy setup | for example `/etc/cloudflared/` | Not part of Virelo or its backups |

Copying: [BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md#copy-backups-off-the-machine).

## What to expect

**Recovery point (how much data you lose).** Everything since the last
snapshot that reached your off-site copy. With the default daily backup
(03:30 plus up to 30 minutes) and a daily off-site copy after it, that is up
to about a day, longer if a backup or a copy failed unnoticed. There is no
continuous archiving of database changes, so nothing between snapshots can
be recovered.

**Recovery time (how long you are down).** Not measured. It is the sum of:

- getting a new Linux host (and a GPU driver, which needs a reboot);
- `install.sh`: packages, Docker, image builds, and downloading the models
  again: about 14 GB for `gpt-oss-20b` plus about 2.3 GB each for BGE-M3 and
  the reranker in GPU mode, more for other models you had installed;
- copying the restic repository back, which depends on its size and your
  link;
- the restore itself, which depends on the size of the databases and files;
- the model server's first start (several minutes for vLLM).

Expect hours rather than minutes. Rehearsing once tells you your real
number.

## Rebuild a lost host

The order matters: put the old configuration and secrets in place **before**
running `install.sh`. Postgres keeps the owner password it is first
initialised with, and the installer only generates passwords that are
missing. Restoring `config/` first means the new Postgres is initialised with
the same passwords as the restored data.

1. **New machine.** Ubuntu (tested) or Debian, x86_64, with at least as much
   disk as before. If you are moving between GPU and CPU-only hardware, or
   to a different number of GPUs, see step 6.

2. **Get the code.** As your normal user:

   ```sh
   git clone https://github.com/AlzyWelzy/virelo.git
   cd virelo
   ```

   Use the same version as the snapshot or newer (the snapshot's
   `manifest.json` records it; see step 4). The current `main` is newer.

3. **Put the repository and password back.** If you used a data directory
   other than `/srv/virelo`, use that path throughout.

   ```sh
   sudo mkdir -p /srv/virelo/backups /srv/virelo/secrets
   sudo rsync -a backup@backup.example.org:/backups/virelo-restic/ /srv/virelo/backups/restic/
   sudo install -m 600 -o root -g root /path/to/saved/restic.password /srv/virelo/secrets/restic.password
   sudo apt install restic
   ```

4. **Find the snapshot and restore configuration and secrets first.**

   ```sh
   sudo restic -r /srv/virelo/backups/restic --password-file /srv/virelo/secrets/restic.password snapshots
   sudo restic -r /srv/virelo/backups/restic --password-file /srv/virelo/secrets/restic.password \
     dump <snapshot-id> /srv/virelo/backups/staging/manifest.json
   sudo restic -r /srv/virelo/backups/restic --password-file /srv/virelo/secrets/restic.password \
     restore <snapshot-id> --target / --include /srv/virelo/config --include /srv/virelo/secrets
   ```

   Write down the snapshot ID; you need it again in step 7.

5. **Run the installer** with the flags you used originally:

   ```sh
   sudo ./install.sh --public-url https://virelo.example.org --admin-email admin@example.org
   ```

   It installs Docker (and, for GPUs, the container toolkit; add
   `--install-nvidia-driver` if the new machine has no driver, and reboot
   when asked), keeps the restored passwords, downloads the default models,
   builds the images and starts an empty Virelo. It may print a setup link
   for the administrator: ignore it, that account disappears when you restore.

6. **Hardware changed?** `config/llm.env` and `VIRELO_MEDIA_GPU` /
   `VIRELO_LLM_GPU` in `config/virelo.env` came from the old machine. The
   installer never rewrites `llm.env`. If the new machine has a different
   GPU layout, or you moved between GPU and CPU mode, fix them after step 7
   (the restore copies `config/` again); see [GPU_SETUP.md](GPU_SETUP.md) and
   [CPU_SETUP.md](CPU_SETUP.md#switching-between-cpu-and-gpu-mode).

7. **Restore the data**, using the snapshot ID from step 4, not `latest`
   (a backup of the empty new install may have been taken in the meantime):

   ```sh
   sudo ./restore.sh <snapshot-id>
   ```

8. **Check.**

   ```sh
   ./doctor.sh
   ```

   Sign in with an existing account, including the TOTP code (this proves
   `master.key` matches the database). Open **Admin → Email** and send a
   test. Re-install any extra models you had under **Admin → Models** or with
   `virelo-cli models pull`; their status is reconciled with the disk when
   the `migrate` job runs.

9. **Publish the site again.** Restore or recreate your Cloudflare Tunnel or
   reverse proxy ([cloudflare-tunnel.md](cloudflare-tunnel.md)). With a new
   tunnel, point the DNS record at it (`cloudflared tunnel route dns
   --overwrite-dns …`), or you will see Cloudflare error 1033.

10. **Start protecting the new host.** Run `sudo ./backup.sh`, check
    `systemctl list-timers virelo-backup.timer`, and set up the off-site copy
    again.

## If something is missing

| Lost | Consequence |
| --- | --- |
| `restic.password` | The backups cannot be decrypted. There is no recovery. |
| The repository copy, but you have the old disk | Mount the old disk and use its `/srv/virelo/backups/restic/`. |
| `master.key` (and no snapshot holds it) | The data restores, but stored secrets cannot be decrypted: every user must set up TOTP again (an administrator resets it, see [administration.md](administration.md#locked-out-administrators)), and email settings must be entered again. |
| You ran `install.sh` before restoring `config/` (skipped step 4) | `restore.sh` brings back the old `virelo.env`, whose `POSTGRES_PASSWORD` no longer matches the new Postgres. `temporal` and `migrate` fail with "password authentication failed for user virelo". Set the owner password to the restored value as in [TROUBLESHOOTING.md](TROUBLESHOOTING.md#install-and-startup). |
