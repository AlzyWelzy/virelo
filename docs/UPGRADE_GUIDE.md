# Upgrade guide

Virelo updates with one script, `update.sh`. This page describes exactly what
it does, what to check before and after, and how to roll back.

An update either follows the branch you have checked out (normally `main`),
or moves to a signed release (`--use-release`, see
[RELEASES.md](RELEASES.md)). Read the matching section of
[CHANGELOG.md](../CHANGELOG.md) before updating.

## The command

```sh
sudo ./update.sh                       # backup, git pull, re-apply host config, images, models, migrate, restart, health check
sudo ./update.sh --no-backup           # skip the backup (only if you have a fresh one)
sudo ./update.sh --no-pull             # rebuild and restart the code that is already checked out
sudo ./update.sh --use-release 1.2.4   # check out tag v1.2.4 and run its signed images
```

Options can be combined. Any other argument stops the script with
"unknown option". Run it from the checkout, with `sudo`, as your normal user
(the script uses `$SUDO_USER` for git and the health check).

## What update.sh does, step by step

1. **Records where you are**: the current commit, the branch (or a detached
   HEAD), and the release in use (`VIRELO_IMAGE_TAG`), if any.
2. **Backs up** with `backup.sh`, unless `--no-backup`. This needs the stack
   running. It prints the snapshot ID ("Rollback point: snapshot …"); the
   script remembers it for the rollback instructions.
3. **Fetches the code**, unless `--no-pull`:
   - stops if tracked files have local changes ("commit or stash them
     first"); untracked files are ignored;
   - normally runs `git pull --ff-only` as the install user, so it stops if
     your branch has diverged from the remote or you are on a detached HEAD;
   - with `--use-release X`, runs `git fetch --tags` and checks out tag `vX`
     (a detached HEAD; later release updates work from there). If the
     directory is not a git checkout, it warns and assumes it already holds
     that version's source.
4. **Prints the version change**: `Version: <before> -> <after>`.
5. **Re-applies the host configuration** by running
   `install.sh --skip-stack -y` (its normal output is hidden; errors still
   show). This re-runs the installer's checks and host steps: package lists,
   Docker and its `daemon.json`, the NVIDIA driver check, the container
   toolkit and CDI with a GPU test container, gVisor, data directories and
   permissions, and missing settings in `virelo.env`. It keeps every
   generated password, keeps CPU mode if you installed with `--cpu-only`
   (remembered in `virelo.env`), and recomputes the GPU-derived settings
   ([GPU_SETUP.md](GPU_SETUP.md#3-which-gpu-runs-what)).
6. **Images**: rebuilds Virelo's images (`compose build --pull`, which also
   refreshes their base images) or, in release mode, verifies the signatures
   of the release images and pulls them by digest. Then pulls the pinned
   third-party images that are missing, with the resumable fallback for
   pulls that fail or hang ([installation.md](installation.md#what-the-installer-does)).
7. **Downloads models the new version needs**: the language model for the
   mode, the embedding and reranking models, and the media models if they
   are enabled ([installation.md](installation.md#media-models)). Models
   already on disk are skipped.
8. **Restarts** with `stack.sh up`. Containers whose image or configuration
   changed are recreated, and containers of the other hardware profile are
   removed. The `migrate` job runs before the API and worker start (see
   [Database migrations](#database-migrations)). The script waits up to 20
   minutes (`VIRELO_WAIT_TIMEOUT`) for every service to be healthy.
9. **Health check**: runs `doctor.sh` as the install user.

If a step after the code changed fails (including the health check), the
script prints the **exact rollback commands** for your situation: your
previous commit, whether the update changed database migrations, and the
snapshot ID from step 2. See [Rolling back](#rolling-back).

Expect a short outage while the API, worker and front-ends restart. If the
model server's container is recreated, chat answers wait until it has loaded
again (several minutes for vLLM); runs in flight are retried, not lost.

## Before you update

- [ ] Read the `Unreleased` section of [CHANGELOG.md](../CHANGELOG.md).
- [ ] `./doctor.sh` passes now, so you can tell new problems from old ones.
- [ ] There is room on disk: rebuilt images and new models need space, also
      under `/var/lib/docker` (`df -h /srv/virelo /var/lib/docker`).
- [ ] Your off-site backup copy is current
      ([BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md)).
- [ ] You know how you installed: the flags you passed to `install.sh`.

## After you update

1. `./doctor.sh` (the script already ran it; run it again once the model
   server has finished loading).
2. Sign in, send a chat message, open `/admin`.
3. If `embed`/`rerank` (or a new service) are unhealthy because a model is
   missing, see the next section.

## Updates that need new models

`update.sh` downloads models a new version needs before it restarts the
stack (step 7). A slow download makes the update slow; an interrupted one
resumes on the next run. Media models follow `VIRELO_MEDIA_MODELS`
([installation.md](installation.md#media-models)).

## Database migrations

- Migrations live in `backend/src/virelo/db/migrations/versions/` and are
  applied by the one-off `migrate` service (`virelo-cli db upgrade`) on
  **every** `stack.sh up`, not only during updates. It upgrades to the newest
  revision as the database owner, re-applies the restricted `virelo_app`
  role's password and grants, and synchronises the model catalog.
- The API and worker only start after `migrate` exits successfully. A failed
  migration leaves them stopped: `./infrastructure/install/stack.sh logs migrate`.
- Migrations only go forward. The scripts never downgrade a database. To go
  back, restore the backup taken before the update (below).
- To see whether an update changed the schema:

  ```sh
  git diff --stat <before> <after> -- backend/src/virelo/db/migrations/versions/
  ```

## Rolling back

Rolling back means: old code, old images, and, if the update migrated the
database, the old data. Anything written since the pre-update backup is
lost in that case.

When an update fails, `update.sh` prints the commands for you, filled in.
They follow this pattern (run from the checkout):

0. **Rolling back from 0.5.0 or later to 0.4.x or earlier:** stop the stack
   first, with the newer scripts still checked out:
   `sudo ./infrastructure/install/stack.sh down`. 0.5.0 changed two Docker
   networks (`backend` became internal and `outbound` has a fixed subnet).
   Older versions cannot recreate those networks while containers use them.
   On a test machine the restore then stopped with `temporal-schema` failing.

1. **The code.** Back to the previous commit, staying on your branch so the
   next `update.sh` can move forward again:

   ```sh
   sudo -u <you> git checkout main && sudo -u <you> git reset --keep <before>
   ```

   (If you were on a detached HEAD, for example a release tag:
   `git checkout --detach <before>`.)

2. **The images.** From source: `sudo ./infrastructure/install/stack.sh build`.
   For a release: `sudo ./install.sh --use-release <previous version> --skip-stack`.

3. **The data**, only **if the update changed migrations**
   (`git diff --stat <before> <after> -- backend/src/virelo/db/migrations/versions/`):
   the older code cannot start on a database that newer migrations changed,
   so restore the snapshot taken just before the update. `latest` is only
   right if no other backup ran since.

   ```sh
   sudo ./restore.sh <snapshot-id> --yes
   ```

   `restore.sh` keeps the image version you set in step 2 and uses the
   images on this machine. `update.sh` checks before it
   changes anything that the release in use has all its images here (and
   downloads and verifies any that are missing). If you roll back to a
   release this machine never ran, pull its images first:
   `sudo ./infrastructure/install/stack.sh pull`. Then `restore.sh` starts the
   stack. **If no migrations changed**, start the stack instead:
   `sudo ./infrastructure/install/stack.sh up` (for a release, step 2 without
   `--skip-stack` already did).

4. Check: `./doctor.sh`.

Not rolled back: the host configuration that `install.sh --skip-stack`
applied, models it downloaded, and third-party images (every one is pinned
in `compose.yaml`, so the old code uses the old versions, which are pulled
again if they were removed).

## When an update fails

| Where it stopped | State | What to do |
| --- | --- | --- |
| Backup ("pg_dump … failed") | Nothing changed | Start the stack (`./infrastructure/install/stack.sh up`), then update again. Use `--no-backup` only if you have a fresh backup. |
| "local changes in …; commit or stash them first" | Nothing changed | `git status`. Keep your changes on a branch or `git stash`, then update again. |
| `git pull --ff-only` fails, or "detached HEAD" | Nothing changed | Your branch diverged, or you are on a detached HEAD (after a rollback or a release checkout). `git checkout main`, or reset your branch to the remote, then update again; or use `--use-release`. |
| "no tag vX" | Nothing changed | The release does not exist (check the version), or the tags could not be fetched. |
| "install.sh --skip-stack failed; run it to see why" | New code checked out, old containers still running; rollback commands printed | Run `sudo ./install.sh --skip-stack` to see the error. A common one after a kernel or driver update: "An NVIDIA driver package is installed but not loaded": reboot. Then `sudo ./update.sh --no-pull`. |
| "signature verification FAILED" | New code checked out, old containers still running; rollback commands printed | Do not use those images. Roll back, or build from source ([RELEASES.md](RELEASES.md#if-verification-fails)). |
| An image or model download fails | New code, old containers still running; rollback commands printed | Check the network and disk, then `sudo ./update.sh --no-pull --no-backup` (downloads resume). |
| During `stack.sh up` (a service never became healthy) | New code, some containers recreated; rollback commands printed | `./doctor.sh`, `./infrastructure/install/stack.sh logs --tail 80 <service>`. Fix and run `sudo ./update.sh --no-pull --no-backup`, or roll back with the printed commands. |
| `doctor.sh` reports failures at the end | Running the new version; rollback commands printed | Wait a few minutes if only `llm` is "starting". Otherwise investigate with [TROUBLESHOOTING.md](TROUBLESHOOTING.md), or roll back. |

## Special cases

- **CPU-only install on a machine that has an NVIDIA GPU** (installed with
  `--cpu-only`): `update.sh` keeps CPU mode, because the installer remembers
  `--cpu-only` in `virelo.env` (`VIRELO_CPU_ONLY=1`). Installs made before
  this was remembered: run `sudo ./install.sh --cpu-only` once (with your
  other flags), then update normally.
- **Staying on a specific commit**: `git fetch`, `git checkout <commit>`,
  then `sudo ./update.sh --no-pull`.
- **Not a git checkout** (for example a release tarball): unpack the new
  version over the old one, then `sudo ./update.sh --no-pull` (add
  `--use-release <version>` for a release).
- **Updating to 0.5.0** stops the whole stack once, between the model
  downloads and the restart, because two Docker networks changed
  (docs/security.md#egress-proxy). Data and volumes are kept. Expect a few
  minutes more downtime than a usual update.
- **Disk space.** A release update downloads several GB of images (about
  30 GB with the GPU images). `update.sh` warns first when the data disk is
  85% full, and afterwards removes the images of releases older than the one
  a rollback would use. At 90% Virelo pauses new jobs until the disk is under
  85% again.
- **Changing settings is not an update.** After editing `virelo.env` or
  `llm.env`, run `./infrastructure/install/stack.sh up` (or restart the one
  service, such as `stack.sh restart llm`).
