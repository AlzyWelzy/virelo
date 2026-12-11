# Operations

All commands run from the Virelo checkout (the directory you cloned).
Commands marked `sudo` need root; the others work as the install user, who
is in the `docker` group.

## Starting and stopping

Virelo runs as the systemd unit `virelo.service`, enabled at install, which
starts the stack at boot.

```sh
sudo systemctl status virelo      # is it up?
sudo systemctl restart virelo     # full stop and start (waits until healthy)
sudo systemctl stop virelo        # stop everything
sudo systemctl start virelo
```

The unit runs `infrastructure/install/stack.sh up` and `stack.sh down`.

## stack.sh: docker compose with Virelo's settings

`infrastructure/install/stack.sh` wraps `docker compose` with the project
name `virelo`, the env file `/srv/virelo/config/virelo.env` and the right
profile (`gpu` or `cpu`). Use it instead of calling `docker compose`
directly.

```sh
./infrastructure/install/stack.sh up                 # start all services and wait until healthy
./infrastructure/install/stack.sh down               # stop and remove containers (data is kept)
./infrastructure/install/stack.sh ps                 # service status
./infrastructure/install/stack.sh logs -f api        # follow one service's logs
./infrastructure/install/stack.sh restart worker
./infrastructure/install/stack.sh up -d llm          # restart the model after editing llm.env
./infrastructure/install/stack.sh exec api virelo-cli --help
```

`stack.sh up` waits up to 20 minutes (`VIRELO_WAIT_TIMEOUT`, in seconds)
for every service to become healthy.

## Health check: doctor.sh

```sh
./doctor.sh           # human-readable report
./doctor.sh --json    # machine-readable summary
```

Read-only: it changes nothing. It checks the OS, free disk and memory,
Docker, the configuration file, GPUs and GPU access from containers, every
service's state and health, the boot unit, the API readiness endpoint, the
login page, that `/admin` refuses anonymous requests, that the language
model answers, that the public URL is reachable (for `https://` URLs),
secrets directory permissions, the sign-up mode, and the age of the last
successful backup. Each problem comes with the command to investigate it.
The exit code is 1 if any check failed.

## Updating: update.sh

```sh
sudo ./update.sh                       # backup, git pull, rebuild, new models, migrate, restart, health check
sudo ./update.sh --no-backup           # skip the backup
sudo ./update.sh --no-pull             # rebuild and restart the code that is checked out
sudo ./update.sh --use-release 1.2.4   # move to a signed release (checks out tag v1.2.4, verifies its images)
```

Steps: back up with `backup.sh` and note the snapshot id; `git pull --ff-only`
as the install user (refuses if you have local changes to tracked files);
re-run `install.sh --skip-stack` to apply host changes (it keeps CPU mode if
you installed with `--cpu-only`, and recomputes the GPU settings); verify and
pull release images, or rebuild Virelo's images; pull missing third-party
images; download models the new version needs; `stack.sh up` (the `migrate`
job applies database migrations before the API and worker start); run
`doctor.sh`. If anything fails after the code changed, or the health check
fails, it prints the exact rollback commands, with the previous commit and
the snapshot id. Details and failure cases:
[UPGRADE_GUIDE.md](UPGRADE_GUIDE.md).

## Backups

Backups are local, encrypted and deduplicated with
[restic](https://restic.net/). `install.sh` enables a daily backup.

```sh
sudo ./backup.sh                  # back up now
sudo ./backup.sh --list           # list snapshots
sudo ./backup.sh --verify         # restore the latest snapshot into a throwaway database and check it
sudo ./backup.sh --install-timer  # daily at about 03:30 (systemd timer virelo-backup.timer)
sudo ./backup.sh --remove-timer
sudo ./restore.sh --pitr-list     # roll the databases back to a moment of the last 3 days:
sudo ./restore.sh --pitr "2026-12-05 14:04 UTC"
```

Between snapshots, PostgreSQL archives its changes continuously, so the
databases can also be rolled back to the minute
([BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md#point-in-time-recovery)).

**What is backed up:** consistent `pg_dump`s of the `virelo`, `temporal`
and `temporal_visibility` databases, `/srv/virelo/config`,
`/srv/virelo/secrets` (including the master encryption key, but not the
restic password), `/srv/virelo/objects`, and Grafana's data.

**Not backed up:** model weights (download them again), metrics and logs.

**Retention:** 7 daily, 4 weekly and 6 monthly snapshots, plus the last 3 pre-update rollback points. Each run ends
with `restic check`.

**Testing a backup:** `sudo ./backup.sh --verify` restores the database
dumps of the latest snapshot into a throwaway Postgres container with no
network, then prints the number of users, conversations and messages in the
restored copy next to the live counts so you can compare them. The
container and the extracted files are removed afterwards. It does not touch
live data. (Counts can differ slightly if people used Virelo since the
snapshot.)

**Where:** `/srv/virelo/backups/restic`, encrypted with the password in
`/srv/virelo/secrets/restic.password`, which `backup.sh` generates on first
use.

> **Important.** Backups sit on the same disk as the data. They protect
> against mistakes and bad updates, not against losing the machine. Copy
> `/srv/virelo/backups/restic` and the restic password to another place
> yourself. Off-site backups are planned, not built.

`doctor.sh` warns if the last successful backup is more than 36 hours old.

Off-site copies, the secrets you need, and restoring after losing the
machine: [BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md) and
[DISASTER_RECOVERY.md](DISASTER_RECOVERY.md).

## Restoring: restore.sh

```sh
sudo ./restore.sh --list          # list snapshots
sudo ./restore.sh latest          # restore this machine's newest snapshot (asks you to type RESTORE; --host NAME for another machine's)
sudo ./restore.sh --yes 1a2b3c4d  # restore a specific snapshot without asking (flags in any order)
```

This **replaces** the current databases, configuration, secrets, object
storage and Grafana data with the snapshot. Anything written since the
snapshot is lost. It stops the application services, restores the files,
recreates and restores each database, then starts the stack. The restic
password must be at `/srv/virelo/secrets/restic.password`; to restore on a
new machine, install Virelo, put the repository and the password back in
place, then run `restore.sh`. It re-keys the database roles to the restored
passwords and keeps the new machine's hardware settings
([DISASTER_RECOVERY.md](DISASTER_RECOVERY.md)).

## Uninstall

```sh
sudo ./uninstall.sh                     # remove containers, virelo.service and the backup timer; keep all data
sudo ./uninstall.sh --remove-images     # also remove Virelo's container images
sudo ./uninstall.sh --purge-data        # also delete /srv/virelo, except backups/, models/ and the backup password (asks to type DELETE)
sudo ./uninstall.sh --purge-everything  # delete all of /srv/virelo, including backups and models
```

Add `--yes` to skip the confirmation. Docker, the NVIDIA driver and
toolkit, and gVisor stay installed because other software may use them.

## Logs

- **Grafana → Explore → Loki** at `/ops/grafana`: every container's logs,
  labelled by `service`, kept 30 days.
- **Command line:** `./infrastructure/install/stack.sh logs --tail 100 api`
  (Docker keeps 5 × 20 MB per container).
- **Audit log:** sign-ins, failed sign-ins, MFA events, password changes,
  user and settings changes by administrators, and workspace changes are
  recorded in the database and shown in the admin console under
  **Audit log**.

## Monitoring

Open `/ops/grafana` as an administrator with MFA. Grafana signs you in
automatically from your Virelo session. The provisioned **Virelo overview**
dashboard (folder "Virelo") shows GPU utilisation, memory, temperature and
power; LLM tokens per second and queued requests; API requests and p95
latency; CPU and memory. The **Virelo model gateway** dashboard shows the
gateway's requests by alias, protocol and status, time to first token,
duration, tokens per second, and slot use and waits by priority.

Prometheus scrapes node-exporter, the DCGM exporter (GPU mode), the API
(`/api/metrics`), vLLM, Temporal and Traefik, and keeps 30 days.

The admin console's **Overview** page also shows service health and live
GPU figures.

Other operator tools, also behind the admin MFA gate:

- `/ops/temporal`: Temporal UI, namespace `virelo`. Every chat turn is a
  `ChatTurn` workflow with id `chat-<run id>`; every email is a `SendEmail`
  workflow.
- `/ops/traefik`: Traefik dashboard (routers, services, middlewares).

## Models

```sh
./infrastructure/install/stack.sh exec api virelo-cli models list
./infrastructure/install/stack.sh exec api virelo-cli models bench --requests 8 --concurrency 4
```

Downloading and switching models: [models.md](models.md).

## Troubleshooting

The most common cases are below; the full guide is
[TROUBLESHOOTING.md](TROUBLESHOOTING.md).

| Symptom | Check |
| --- | --- |
| `doctor.sh` says a service is unhealthy | `./infrastructure/install/stack.sh logs --tail 80 <service>` |
| Chat answers never start | `stack.sh logs --tail 80 llm` (first vLLM start can take several minutes), then `stack.sh logs worker` |
| Containers cannot see the GPU | `./doctor.sh` (checks `cdi` and `gpu-containers` print the fix for your toolkit); see [GPU_SETUP.md](GPU_SETUP.md#2-nvidia-container-toolkit-and-cdi) |
| No emails arrive | Admin console → **Email**: provider settings, **Send test**, and the outbox status of each message |
| The public URL does not load but `doctor.sh` is fine locally | The tunnel or reverse proxy, and DNS; see [cloudflare-tunnel.md](cloudflare-tunnel.md) |
| An administrator lost their authenticator | Another administrator uses **Users → Reset two-factor authentication**. With no other administrator, see [administration.md](administration.md#locked-out-administrators). |
