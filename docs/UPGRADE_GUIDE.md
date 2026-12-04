# Upgrade guide

Virelo updates with one script, `update.sh`. This page describes exactly what
it does, what to check before and after, and how to roll back.

Virelo has no tagged releases yet. An update moves your checkout to the
newest commit of the branch you have checked out (normally `main`). Read the
`Unreleased` section of [CHANGELOG.md](../CHANGELOG.md) before updating.

## The command

```sh
sudo ./update.sh                # backup, git pull, re-apply host config, rebuild, migrate, restart, health check
sudo ./update.sh --no-backup    # skip the backup (only if you have a fresh one)
sudo ./update.sh --no-pull      # rebuild and restart the code that is already checked out
```

Both options can be combined. Any other argument stops the script with
"unknown option". Run it from the checkout, with `sudo`, as your normal user
(the script uses `$SUDO_USER` for git and the health check).

## What update.sh does, step by step

1. **Records the current commit** (`git rev-parse --short HEAD`).
2. **Backs up** with `backup.sh`, unless `--no-backup`. This needs the stack
   running. The backup prints its snapshot ID ("Backup complete: …"):
   **note it**, it is your rollback point.
3. **Fetches the code**, unless `--no-pull`:
   - stops if the checkout is not a git repository ("use --no-pull");
   - stops if tracked files have local changes ("commit or stash them
     first"); untracked files are ignored;
   - runs `git pull --ff-only` as the install user, so it stops if your
     branch has diverged from the remote, or if you are on a detached HEAD.
4. **Prints the version change**: `Version: <before> -> <after>`. Note
   `<before>` too.
5. **Re-applies the host configuration** by running
   `install.sh --skip-stack -y` (its normal output is hidden; errors still
   show). This re-runs the installer's checks and host steps: package lists,
   Docker and its `daemon.json`, the NVIDIA driver check, the container
   toolkit and CDI with a GPU test container, gVisor, data directories and
   permissions, and missing settings in `virelo.env`. It keeps every
   generated password and never rewrites `llm.env`. It **does not download
   models** (see [New models](#updates-that-need-new-models)).
6. **Pulls third-party images** named in `compose.yaml`
   (`compose pull --ignore-buildable`) and **rebuilds Virelo's images**
   (`compose build --pull`, which also refreshes their base images).
7. **Restarts** with `stack.sh up`. Containers whose image or configuration
   changed are recreated. The `migrate` job runs before the API and worker
   start (see [Database migrations](#database-migrations)). The script waits
   up to 20 minutes (`VIRELO_WAIT_TIMEOUT`) for every service to be healthy.
8. **Health check**: runs `doctor.sh` as the install user. If it reports a
   failure, `update.sh` prints a warning with the commit you came from.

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

`update.sh` never downloads models, because the installer step it runs
(`--skip-stack`) stops before the download steps. If an update adds a service
that needs a model you do not have, that service will not become healthy and
`stack.sh up` waits until it times out. Example: the update that added the
knowledge base needs `BAAI/bge-m3` and `BAAI/bge-reranker-v2-m3`.

Fix: run the installer again with the flags you installed with. It downloads
missing default models, rebuilds and starts the stack, and is safe to re-run:

```sh
sudo ./install.sh --public-url https://virelo.example.org
```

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

As the install user, in the checkout (not with `sudo`, so the files stay
yours):

1. Go back to the previous commit:

   ```sh
   git checkout <before>
   ```

2. Rebuild the images for that code. (`stack.sh up` alone would keep using
   the images built from the newer code.)

   ```sh
   ./infrastructure/install/stack.sh build
   ```

3. **If the update changed migrations** (see the `git diff` above), restore
   the snapshot taken just before the update. The older code cannot start on
   a database that newer migrations changed. Use the snapshot ID you noted;
   `latest` is only right if no other backup ran since.

   ```sh
   sudo ./restore.sh <snapshot-id>
   ```

   `restore.sh` stops the services, restores, and starts the stack with the
   images you just built.

   **If no migrations changed**, just restart:

   ```sh
   ./infrastructure/install/stack.sh up
   ```

4. Check: `./doctor.sh`.

5. You are now on a detached HEAD, where `update.sh` cannot pull. When the
   problem is fixed upstream, go back to the branch and update:

   ```sh
   git checkout main
   sudo ./update.sh
   ```

Not rolled back: the host configuration that `install.sh --skip-stack`
applied, and third-party images. `compose.yaml` pins most images to a
version, but `seaweedfs` defaults to the `latest` tag and `llm-cpu` to the
llama.cpp `server` tag, so an update can pull newer versions of those
two, and rolling back the code does not bring the old ones back. You can pin
them by setting `SEAWEEDFS_VERSION` and `LLAMACPP_VERSION` in
`/srv/virelo/config/virelo.env`.

## When an update fails

| Where it stopped | State | What to do |
| --- | --- | --- |
| Backup ("pg_dump … failed") | Nothing changed | Start the stack (`./infrastructure/install/stack.sh up`), then update again. Use `--no-backup` only if you have a fresh backup. |
| "local changes in …; commit or stash them first" | Nothing changed | `git status`. Keep your changes on a branch or `git stash`, then update again. |
| `git pull --ff-only` fails | Nothing changed | Your branch diverged, or you are on a detached HEAD (after a rollback). `git checkout main`, or reset your branch to the remote, then update again. |
| "install.sh --skip-stack failed; run it to see why" | New code checked out, old containers still running | Run `sudo ./install.sh --skip-stack` to see the error. A common one after a kernel or driver update: "An NVIDIA driver package is installed but not loaded": reboot. Then `sudo ./update.sh --no-pull`. |
| During `stack.sh up` (a service never became healthy) | New code, some containers recreated | The script exits without printing the rollback hint; take `<before>` from the "Version:" line. `./doctor.sh`, `./infrastructure/install/stack.sh logs --tail 80 <service>`. A missing model: [above](#updates-that-need-new-models). Otherwise fix and run `sudo ./update.sh --no-pull --no-backup`, or [roll back](#rolling-back). |
| `doctor.sh` reports failures at the end | Running the new version | Wait a few minutes if only `llm` is "starting". Otherwise investigate with [TROUBLESHOOTING.md](TROUBLESHOOTING.md), or roll back. |

## Special cases

- **CPU-only install on a machine that has an NVIDIA GPU** (installed with
  `--cpu-only`): do **not** use `update.sh`. The installer step it runs
  does not remember `--cpu-only` and would switch the installation to GPU
  mode. Update by hand instead; see
  [CPU_SETUP.md](CPU_SETUP.md#updating-a---cpu-only-install-on-gpu-hardware).
  On machines without an NVIDIA GPU, CPU mode is detected every time and
  `update.sh` works normally.
- **Staying on a specific commit**: `git fetch`, `git checkout <commit>`,
  then `sudo ./update.sh --no-pull`.
- **Not a git checkout** (for example a downloaded archive): unpack the new
  version over the old one, then `sudo ./update.sh --no-pull`.
- **Changing settings is not an update.** After editing `virelo.env` or
  `llm.env`, run `./infrastructure/install/stack.sh up` (or restart the one
  service, such as `stack.sh restart llm`).
