# Disaster recovery

What to do when the server, or the disk under `/srv/virelo`, is gone, and
what you must prepare **before** that happens. How backups work in detail:
[BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md).

> **Status: partly verified.** Off-site copying, and restoring the latest
> off-site snapshot's databases into a throwaway Postgres
> (`backup.sh --verify --offsite`), were tested on the development server. A
> rebuild of a lost host from an off-site copy has not been tested end to
> end. Rehearse it on a spare machine or VM before you rely on it.

## Prepare now

Virelo's backups are local. If the machine is lost, so are they, unless they
were copied: set up an off-site copy with `sudo ./backup.sh --offsite-setup`
([how](BACKUP_AND_RESTORE.md#off-site-copies)) or copy the repository
yourself. Have these somewhere other than the server:

| Item | Where it lives on the server | Why |
| --- | --- | --- |
| A recent copy of the restic repository: the off-site repository, or your own copy | off-site, or `/srv/virelo/backups/restic/` | Your data |
| `backup-offsite.env` and `restic-offsite.password` (with an off-site repository) | `/srv/virelo/secrets/` | Where the off-site repository is, its credentials and its password. Not inside the snapshots. |
| `restic.password` | `/srv/virelo/secrets/restic.password` | Without it the repository cannot be read. Not inside the snapshots. |
| `master.key` (recommended) | `/srv/virelo/secrets/master.key` | Inside every snapshot; a separate copy guards against a damaged repository |
| `virelo.env` (recommended) | `/srv/virelo/config/virelo.env` | Same |
| The `install.sh` flags you used | | `--public-url`, `--admin-email`, `--cpu-only`, `--hf-token-file` |
| Your tunnel or reverse-proxy setup | for example `/etc/cloudflared/` | Not part of Virelo or its backups |

Copying: [BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md#off-site-copies).

## What to expect

**Recovery point (how much data you lose).** Everything since the last
snapshot that reached your off-site copy. With the default daily backup
(03:30 plus up to 30 minutes) and a daily off-site copy after it, that is up
to about a day, longer if a backup or a copy failed unnoticed. The
continuous archive of database changes used for
[point-in-time recovery](BACKUP_AND_RESTORE.md#point-in-time-recovery) stays on
the lost machine, so nothing between off-site snapshots can be recovered.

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

Install a fresh Virelo, then restore into it. `restore.sh` handles the
differences between the two machines:

- Postgres keeps the role passwords it was first initialised with (the new
  install's), while the restored `virelo.env` holds the old ones. After
  loading the databases, `restore.sh` sets the `virelo` and `virelo_app`
  roles to the restored passwords, so `migrate`, Temporal and the API can log
  in.
- Settings that describe the machine rather than the data are kept from the
  new install: CPU or GPU mode (`VIRELO_PROFILES`, `VIRELO_CPU_ONLY`), the GPU
  count and assignment, the embeddings image, ComfyUI's VRAM reserve, the
  HTTP port, the data directory and the image version (`VIRELO_IMAGE_TAG`).
  If the snapshot comes from the other mode (GPU vs CPU), the new machine's
  `llm.env` is kept and the snapshot's is saved as `llm.env.from-backup`.

1. **New machine.** Ubuntu (tested) or Debian, x86_64, with at least as much
   disk as before. If you are moving between GPU and CPU-only hardware, or
   to a different number of GPUs, see step 6.

2. **Get the code.** As your normal user:

   ```sh
   git clone https://github.com/AlzyWelzy/virelo.git
   cd virelo
   ```

   Use the same version as the snapshot or newer (the snapshot's
   `manifest.json` records it; see step 4). The current `main` is newer. For
   a release, check out its tag (`git checkout v1.2.3`) and add
   `--use-release 1.2.3` to the installer in step 5.

3. **Put the repository and password back.** If you used a data directory
   other than `/srv/virelo`, use that path throughout.

   *With an off-site repository* (`backup.sh --offsite-setup`), you only need
   its two files; the data stays where it is until step 7:

   ```sh
   sudo mkdir -p /srv/virelo/secrets
   sudo install -m 600 -o root -g root /path/to/saved/backup-offsite.env /srv/virelo/secrets/backup-offsite.env
   sudo install -m 600 -o root -g root /path/to/saved/restic-offsite.password /srv/virelo/secrets/restic-offsite.password
   ```

   For an **SFTP** repository, `restic` connects as root with root's SSH key and `~/.ssh/config`. Put back the
   key (and the `Host` entry, if you used one) that the old server used, or authorise a new key on the backup
   host, then check with `sudo ssh <host>` before restoring:

   ```sh
   sudo install -d -m 700 /root/.ssh
   sudo install -m 600 /path/to/saved/id_ed25519 /root/.ssh/id_ed25519
   sudo install -m 644 /path/to/saved/ssh_config /root/.ssh/config
   ```

   `restore.sh` installs `restic` if it is missing.

   Then use `sudo ./restore.sh --offsite --list` in step 4 to find the
   snapshot (`dump` the manifest with the repository and password from those
   files), and `sudo ./restore.sh --offsite <snapshot-id>` in step 7. The
   installer in step 5 leaves both files in place.

   *With your own copy of the repository*:

   ```sh
   sudo mkdir -p /srv/virelo/backups /srv/virelo/secrets
   sudo rsync -a backup@backup.example.org:/backups/virelo-restic/ /srv/virelo/backups/restic/
   sudo install -m 600 -o root -g root /path/to/saved/restic.password /srv/virelo/secrets/restic.password
   sudo apt install restic
   ```

4. **Find the snapshot.**

   ```sh
   sudo restic -r /srv/virelo/backups/restic --password-file /srv/virelo/secrets/restic.password snapshots
   sudo restic -r /srv/virelo/backups/restic --password-file /srv/virelo/secrets/restic.password \
     dump <snapshot-id> /srv/virelo/backups/staging/manifest.json
   ```

   Write down the snapshot ID; you need it again in step 7.

5. **Run the installer** with the flags you used originally:

   ```sh
   sudo ./install.sh --public-url https://virelo.example.org --admin-email admin@example.org
   ```

   It installs Docker (and, for GPUs, the container toolkit; add
   `--install-nvidia-driver` if the new machine has no driver, and reboot
   when asked), generates new passwords, downloads the default models,
   builds the images and starts an empty Virelo. It may print a setup link
   for the administrator: ignore it, that account disappears when you restore.

6. **Hardware changed?** Nothing to do before restoring: `restore.sh` keeps
   the new machine's hardware settings (see above). Only `VIRELO_LLM_GPU`, if
   you had set it, comes from the snapshot; check it against `nvidia-smi -L`
   after step 7 ([GPU_SETUP.md](GPU_SETUP.md)).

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
| "password authentication failed for user virelo" after a restore made with an older `restore.sh` | Older versions did not re-key the database roles, so the restored `virelo.env` no longer matched the new Postgres. Run the restore again with the current `restore.sh`, or set the owner password to the restored value as in [TROUBLESHOOTING.md](TROUBLESHOOTING.md#install-and-startup). |
