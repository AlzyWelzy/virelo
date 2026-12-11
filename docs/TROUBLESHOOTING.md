# Troubleshooting

Each entry gives a symptom, the likely cause and the fix. Start with
`./doctor.sh`: it is read-only, checks the host, GPUs, every service and the
main endpoints, and prints the command to investigate each problem it finds.

All commands run from the Virelo checkout (the directory you cloned). Those
marked `sudo` need root; the others work as the install user, who is in the
`docker` group. `stack.sh` below means `./infrastructure/install/stack.sh`,
the wrapper around `docker compose` that adds Virelo's env file, project name
and profile. Always use it instead of calling `docker compose` directly.

If nothing here helps, see [SUPPORT.md](../SUPPORT.md) for how to ask.

## First steps

```sh
./doctor.sh                                          # what is wrong, and what to run next
./doctor.sh --json                                   # the same, machine-readable
./infrastructure/install/stack.sh ps                 # state and health of every service
./infrastructure/install/stack.sh logs --tail 100 api
./infrastructure/install/stack.sh logs -f worker     # follow live
sudo systemctl status virelo                         # the boot unit
sudo journalctl -u virelo -b                         # its output since the last boot
```

`doctor.sh` exits with code 1 if any check failed. Warnings (such as
"starting" or an old backup) do not fail it.

Logs are also in Grafana at `/ops/grafana` (Explore → Loki, label
`service`), kept for 30 days. Docker keeps 5 × 20 MB per container for
`stack.sh logs`.

## The services

Service names as used by `stack.sh` and `doctor.sh`. The GPU profile runs
`llm`, `embed`, `rerank` and `dcgm-exporter`; the CPU profile runs
`llm-cpu`, `embed-cpu` and `rerank-cpu` instead (they answer on the same
internal names `llm`, `embed` and `rerank`).

The table lists the main services at the time of writing. To see every
service in your version, run
`./infrastructure/install/stack.sh config --services`; health checks and
start periods are in `compose.yaml`.

| Service | What it is | Health check | Allowed start time |
| --- | --- | --- | --- |
| `socket-proxy` | Read-only Docker API for Traefik and Alloy | none | |
| `traefik` | Entry point on `127.0.0.1:8080`, routes by path | `traefik healthcheck --ping` | |
| `postgres` | Postgres 19 + pgvector (`virelo`, `temporal`, `temporal_visibility`) | `pg_isready` and `select 1` | 20 s + retries |
| `valkey` | Rate-limit counters | `valkey-cli ping` | |
| `seaweedfs` | S3 object storage for files | master and S3 status pages | 20 s + retries |
| `temporal-schema` | One-off: creates or updates Temporal's schema | must exit 0 | |
| `temporal` | Durable workflows | system-info API | 30 s + retries |
| `temporal-namespace` | One-off: creates namespace `virelo` | must exit 0 | |
| `temporal-ui` | Temporal UI at `/ops/temporal` | none | |
| `llm` / `llm-cpu` | vLLM on a GPU / llama.cpp on CPU | `GET /health` | 900 s / 300 s |
| `embed`, `rerank` / `embed-cpu`, `rerank-cpu` | Text Embeddings Inference with BGE-M3 and bge-reranker-v2-m3 | `GET /health` | 120 s / 300 s |
| `migrate` | One-off: database migrations as the owner role | must exit 0 | |
| `api` | FastAPI backend | `GET /api/health/ready` returns 200 | 20 s + retries |
| `worker` | Temporal worker (chat runs, email, jobs) | heartbeat file younger than 60 s | 30 s + retries |
| `web`, `admin` | Next.js front-ends | `/login`, `/admin/healthz` | 20 s + retries |
| `prometheus`, `node-exporter`, `dcgm-exporter`, `loki`, `alloy`, `grafana` | Monitoring | Prometheus only | |

Start order: `postgres` → `temporal-schema` → `temporal` →
`temporal-namespace`; `migrate` after `postgres`; `api` after `migrate`,
`valkey`, `temporal-namespace` and `seaweedfs`; `worker` after `migrate`,
`valkey` and `temporal-namespace`; `web` and `admin` after `api` is
healthy. Nothing waits for the model server: the site can be up while the
model is still loading.

`stack.sh up` waits up to 20 minutes for everything to become healthy
(`VIRELO_WAIT_TIMEOUT`, in seconds); `install.sh` waits up to 15 minutes.

## Health endpoints

| URL (on the server) | Meaning |
| --- | --- |
| `http://127.0.0.1:8080/api/health/live` | The API process is up. `doctor.sh` uses it to test the public URL. |
| `http://127.0.0.1:8080/api/health/ready` | 200 with `"status": "ready"` when the database, Valkey and Temporal answer; 503 with `"not_ready"` and the failing check otherwise. |
| `http://127.0.0.1:8080/login` | Should return 200 (web app). |
| `http://127.0.0.1:8080/admin` with `Accept: application/json` | Should return 401 to an anonymous request (forward-auth works). |

```sh
curl -s http://127.0.0.1:8080/api/health/ready
```

`/api/health/ready` does not check object storage or the model server. For
the model, `doctor.sh` asks the API container to list the models served at
`VIRELO_LLM_BASE_URL` (check name `llm`).

## Install and startup

| Symptom | Cause | Fix |
| --- | --- | --- |
| `install.sh` stops with "GPU found but no driver." | An NVIDIA GPU is present but no driver is installed. | Re-run with `--install-nvidia-driver` (Ubuntu only), reboot when asked, run the same command again. Or use `--cpu-only`. See [GPU_SETUP.md](GPU_SETUP.md). |
| `install.sh` exits with code 3 after installing a driver | Expected: the new driver needs a reboot. | Reboot, then run the same `install.sh` command again. |
| "An NVIDIA driver package is installed but not loaded." | A driver package is installed but `nvidia-smi` fails (not rebooted yet, Secure Boot blocking the module, or a broken install). | Reboot. If it still fails, fix the driver yourself; Virelo never replaces an existing driver. |
| "Some services did not become healthy. Run ./doctor.sh" | A service failed its health check within 15 minutes. | `./doctor.sh`, then `stack.sh logs --tail 80 <service>` for each failing service. The usual one on a first install is `llm` (see [The model server](#the-model-server)). |
| `required variable VIRELO_SESSION_SECRET is missing a value: run install.sh` | `docker compose` was run directly, without Virelo's env file. | Use `./infrastructure/install/stack.sh …`. If `/srv/virelo/config/virelo.env` really is missing, run `sudo ./install.sh`. |
| `doctor.sh`: `daemon not reachable (is it running? is <user> in the docker group?)` | The installer added you to the `docker` group, but your login session predates it. | Log out and back in (or use `sudo ./doctor.sh`). If Docker is down: `sudo systemctl start docker`. |
| `doctor.sh`: "/srv/virelo/config/virelo.env missing or unreadable" | Not installed, or you are not in the `docker` group (the file is `root:docker`, mode 0640). | As above. |
| `doctor.sh`: `boot` "virelo.service not enabled" | The unit exists but is disabled. | `sudo systemctl enable virelo` |
| After a reboot the site is down for a minute or two | Services start in dependency order. On the reference server everything is up about 90 s after boot; the model takes longer on a first start. | Wait, then `./doctor.sh`. `sudo journalctl -u virelo -b` shows the start. |
| `virelo.service` failed at boot | `stack.sh up` timed out (20 minutes) or a service never became healthy. | `sudo journalctl -u virelo -b`, `./doctor.sh`, then `sudo systemctl restart virelo` once fixed. |
| `migrate` exits non-zero; `api` and `worker` never start | A migration failed, or the database owner password does not match (see the next row). | `stack.sh logs migrate`. |
| `temporal` or `migrate` logs show "password authentication failed for user virelo" | `POSTGRES_PASSWORD` in `virelo.env` was changed after Postgres was first initialised (Postgres keeps the password it was initialised with), or a restore was made with an older `restore.sh`, which did not re-key the roles. | Put the original value back in `/srv/virelo/config/virelo.env`. If it is lost, set the role's password to the value now in the file: `stack.sh exec -T postgres psql -U virelo -d postgres -c "ALTER ROLE virelo PASSWORD '<value from virelo.env>'"`, then `stack.sh up`. |

## GPUs and CDI

Virelo hands GPUs to containers through CDI (Container Device Interface).
Services request devices such as `nvidia.com/gpu=0`, `nvidia.com/gpu=1` or
`nvidia.com/gpu=all`; the `--gpus` flag and the `nvidia` Docker runtime are
not used. Background: [GPU_SETUP.md](GPU_SETUP.md).

Check by hand:

```sh
nvidia-smi                                   # the host driver works
docker info | grep -i cdi                    # Docker lists nvidia.com/gpu=... devices
docker run --rm --device nvidia.com/gpu=all ubuntu:24.04 nvidia-smi -L   # the test install.sh and doctor.sh run
```

| Symptom | Cause | Fix |
| --- | --- | --- |
| `doctor.sh`: `driver` "GPU mode configured but nvidia-smi fails" | No driver loaded: not rebooted after a driver install, or the driver was removed. | Reboot after a driver install, or re-run `sudo ./install.sh`. |
| `nvidia-smi`: "Failed to initialize NVML: Driver/library version mismatch" | The driver packages were upgraded (for example by unattended upgrades) but the old kernel module is still loaded. | Reboot. |
| `doctor.sh`: `cdi` "no CDI spec" or `gpu-containers` "containers cannot see GPUs" | The CDI specification is missing or out of date, typically after a driver change. | Follow `doctor.sh`'s hint, which depends on the toolkit: with the `nvidia-cdi-refresh` service, `sudo systemctl restart nvidia-cdi-refresh.service` (writes `/var/run/cdi/nvidia.yaml`); without it, `sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml`. Then `sudo systemctl restart docker` and `./infrastructure/install/stack.sh up`. |
| `doctor.sh`: `cdi` "both … exist" | An older installer wrote `/etc/cdi/nvidia.yaml` on a machine whose toolkit refreshes `/var/run/cdi/nvidia.yaml`. The `/etc` copy is not refreshed after driver updates. | If GPUs go missing after a driver update, `sudo rm /etc/cdi/nvidia.yaml && sudo systemctl restart docker`. |
| `doctor.sh`: `profile` "containers of the inactive profile still running" | The installation switched between CPU and GPU mode and the old containers were not removed. | `./infrastructure/install/stack.sh up` removes them. |
| A GPU service will not start, with an error mentioning unresolvable CDI devices such as `nvidia.com/gpu=1` | The GPU index does not exist on this machine, for example `VIRELO_MEDIA_GPU=1` on a single-GPU host. | `sudo ./install.sh` (with your flags) recomputes `VIRELO_MEDIA_GPU` for the GPUs present. `VIRELO_LLM_GPU` is never set by the installer: fix it in `/srv/virelo/config/virelo.env` to an index `nvidia-smi -L` shows, then `stack.sh up`. |
| `llm` exits with a CUDA out-of-memory or "not enough KV cache" error | Another process holds memory on that GPU, or the context length does not fit. | `nvidia-smi` to see what uses the GPU. Lower `VIRELO_LLM_MAX_LEN` in `/srv/virelo/config/llm.env` (for example to 32768), then `stack.sh restart llm`. On one shared GPU, see [GPU_SETUP.md](GPU_SETUP.md#one-gpu). |
| `embed` / `rerank` crash at start on a GPU other than an NVIDIA L4 | The Text Embeddings Inference image does not match the GPU's architecture (installs made before the installer detected it used `89-1.10.0`, which is for compute capability 8.9). | `sudo ./install.sh` (with your flags) sets `TEI_GPU_VERSION` for the GPU; or set it by hand, see [GPU_SETUP.md](GPU_SETUP.md#embedding-and-reranking-images). |
| `install.sh` / `update.sh`: "docker pull … failed or took longer than …; downloading it resumably" | `docker pull` failed or hung, typically on large layers from ghcr.io or a CDN (HTTP/2 stream errors). | Nothing: the installer downloads the image over HTTP/1.1, resuming each layer, and loads it. Partial layers are kept in `/srv/virelo/cache/oci/` and resumed on the next run. Change the limit with `VIRELO_PULL_TIMEOUT` (seconds, default 1800). |

## The model server

| Symptom | Cause | Fix |
| --- | --- | --- |
| `doctor.sh`: `llm` "starting", and "language model not answering" | vLLM is still loading. The first start after an install or update takes several minutes; the health check allows 15 minutes. | Wait and watch: `stack.sh logs -f llm`. |
| Chat answers do not start, but nothing is broken | The model is still loading. | Nothing to do. Model calls in a chat run are retried with backoff for up to 20 minutes, so a message sent while the model loads is answered once it is ready. |
| A chat run fails after about 20 minutes | The model server was unavailable for the whole retry window. | `stack.sh logs --tail 80 llm`, fix the cause, then send the message again. |
| `llm` log: "Model not found at /models/…", restarting every minute | `VIRELO_LLM_PATH` in `llm.env` points to a directory without the model. | Download it: `stack.sh run --rm --no-deps migrate virelo-cli models pull <org>/<name>`. See [models.md](models.md). |
| `llm` exits: "set VIRELO_LLM_PATH in llm.env" (GPU) or "set VIRELO_LLM_GGUF in llm.env" (CPU) | `llm.env` was written for the other mode. The installer never overwrites `llm.env`. | Fix `/srv/virelo/config/llm.env` for the current mode; see [CPU_SETUP.md](CPU_SETUP.md#switching-between-cpu-and-gpu-mode). |
| The model answers but never uses tools | The model or its `VIRELO_LLM_ARGS` lack a working tool-call parser. | Use the parser for the model family in `VIRELO_LLM_ARGS`. The default `gpt-oss-20b` settings are verified. |
| Answers are cut off | Each response is limited to 4,096 output tokens, and each turn to 16 model requests and 12 tool calls. These are code defaults (`backend/src/virelo/config.py`) and cannot be changed in `virelo.env`. | None, by design. |

## Public URL and Cloudflare Tunnel

Check from the server first: if `curl -s http://127.0.0.1:8080/api/health/ready`
is fine, the problem is between the internet and the server. Setup:
[cloudflare-tunnel.md](cloudflare-tunnel.md).

| Symptom | Cause | Fix |
| --- | --- | --- |
| Cloudflare error **1033** | Cloudflare cannot find a running `cloudflared` for the tunnel your DNS record points to: `cloudflared` is stopped, or the record points to a deleted or different tunnel. | `sudo systemctl status cloudflared` and `sudo journalctl -u cloudflared`. Check the hostname's DNS record names this tunnel; re-point it with `cloudflared tunnel route dns --overwrite-dns <tunnel> virelo.example.org`. Make sure only one tunnel claims the hostname. |
| Cloudflare 502 / "Bad gateway" | `cloudflared` runs, but nothing answers on `127.0.0.1:8080`. | `stack.sh ps traefik`, `./doctor.sh`. Check the ingress `service:` is `http://127.0.0.1:8080` (or your `VIRELO_HTTP_PORT`). |
| `doctor.sh`: `public-url` warning | The `https://` public URL did not return 200 for `/api/health/live` (DNS, tunnel or proxy). A fresh install before DNS is set up warns here too. | As above. |
| Sign-in seems to work, then you are back at the login page | You opened Virelo at an address other than `VIRELO_PUBLIC_URL`. With an `https://` public URL the session cookie is marked `Secure`, so a browser on `http://localhost:8080` (for example over an SSH port forward) drops it. | Use the public URL, or for a local-only install set `--public-url http://localhost:8080`. |
| Forms fail with 403 | State-changing requests must carry an `Origin` that matches `VIRELO_PUBLIC_URL`. | Same as above: browse at the public URL. Change it with `sudo ./install.sh --public-url https://virelo.example.org` (plus the flags you installed with). |
| Links in emails point to `http://localhost:8080` | The public URL was never set. | As above. |
| `/admin` or `/ops/…` redirect you to **Settings → Security** | Administrators must enable TOTP first. | Enable two-factor authentication, sign in again. |
| `/admin` returns 401 to `curl` | Expected: forward-auth refuses anonymous requests. | None. |

## Sign-in, rate limits and quotas

Limits are fixed-window counters in Valkey, keyed by client IP, email or
user (table in [security.md](security.md#rate-limits)). Over a limit the API
returns 429, "Too many attempts. Try again shortly."

| Symptom | Cause | Fix |
| --- | --- | --- |
| One user gets "Too many attempts" | They hit a limit, such as 10 sign-ins per 10 minutes for one email. | Wait for the window to pass (10 minutes or 1 hour). To clear all counters at once: `./infrastructure/install/stack.sh exec -T valkey sh -c "valkey-cli --scan --pattern 'rl:*' \| xargs -r valkey-cli del"` |
| **Everyone** gets "Too many attempts" at the same time | All visitors appear to come from one IP. Behind a reverse proxy other than Cloudflare, the proxy does not set `X-Real-IP`, so every request carries the proxy's address. | Configure the proxy as in [cloudflare-tunnel.md](cloudflare-tunnel.md#other-reverse-proxies): remove `CF-Connecting-IP` and set `X-Real-IP` to the client address. |
| "You already have N answers in progress" (429) | The user's `max_concurrent_runs` quota (default 3). | Wait, or raise it under **Users → Edit quotas**. |
| "Your daily token allowance on this installation is used up" (429) | The user's `daily_tokens` quota (default: no limit) over the last 24 hours. | Raise or clear it under **Users → Edit quotas**. |
| "You already have N jobs running or queued" (429) | The user's `max_concurrent_jobs` quota (default 4) for jobs such as document indexing. | Wait for jobs to finish, or raise the quota. |
| "Daily allowance '…' on this installation is used up" (429) | A per-day job quota, such as `documents_per_day` (default 500). | Raise it, or wait. |
| An administrator lost their authenticator, or is locked out | | See [administration.md](administration.md#locked-out-administrators). |
| The setup link from the installer expired | Links are valid for 7 days. | `./infrastructure/install/stack.sh exec api virelo-cli admin ensure --email you@example.org --show-link` |

## Email delivery

Every message goes to the outbox first; a Temporal `SendEmail` workflow
delivers it, with up to 8 attempts and growing delays up to an hour apart.
Look at **Admin → Email → Outbox** for each message's status and last
error. Send a test from the command line:

```sh
./infrastructure/install/stack.sh exec api virelo-cli email test --to you@example.org
```

| Symptom | Cause | Fix |
| --- | --- | --- |
| Status `not_configured` | No provider was set when delivery was attempted. Normal on a fresh install. | Configure a provider ([administration.md](administration.md#email)), then **Resend**. |
| Status `failed` with an authentication error | Wrong username or password, or the mailbox does not allow SMTP sign-in. Office 365, for example, needs SMTP AUTH enabled for the sending mailbox. | Fix the account, then save the settings again and **Send test**. |
| Status `failed` with a timeout or connection error | Outbound SMTP is blocked. Many hosting providers block port 25. | Use port 587 with `starttls` or 465 with `ssl`, or an HTTP API provider (Resend, Brevo). |
| Status `failed`: sender rejected | Resend and Brevo only send from a verified domain or sender. | Verify the from address with the provider. |
| Status `sent`, but nothing arrives | The provider accepted the message; the receiving side filtered it. | Check spam folders, and SPF/DKIM/DMARC for your sending domain. |
| Status `queued` for a long time | Waiting for a retry, or the `worker` is down. | `stack.sh ps worker`, `stack.sh logs --tail 80 worker`. The workflow is visible at `/ops/temporal`. |

Only Office 365 SMTP has been verified. The Resend, Brevo and Amazon SES SMTP
code paths are untested ([IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md)).

## Disk space

`doctor.sh` fails the `disk` check below 20 GB free on `/srv/virelo` and
warns below 60 GB. It does not check `/var/lib/docker`, where images and
build cache live, which may be on another file system.

What uses space under `/srv/virelo`:

| Path | Grows with | Bounded by |
| --- | --- | --- |
| `models/` | Every model you download (`gpt-oss-20b` about 14 GB; BGE-M3 and the reranker about 2.3 GB each) | Nothing: delete models you no longer use |
| `data/postgres/` | Users' data | Nothing |
| `objects/` | Uploaded files | The per-user `max_storage_gb` quota (default 50) |
| `backups/restic/` | Changes in data | Retention: 7 daily, 4 weekly, 6 monthly snapshots, plus the last 3 pre-update ones |
| `data/prometheus/`, `data/loki/` | Time | 30 days |

```sh
df -h /srv/virelo /var/lib/docker
sudo du -sh /srv/virelo/* | sort -h
docker system df
```

Fixes:

- Remove models you do not use:
  `./infrastructure/install/stack.sh exec api virelo-cli models list`, then
  delete the folder `/srv/virelo/models/<org>/<name>` of one that no service
  uses (check `llm.env` and `compose.yaml` first).
- Remove old images and build cache: `docker image prune` and
  `docker builder prune`. Each `update.sh` rebuilds Virelo's images.
- If Postgres ran out of space it stops accepting writes; free space, then
  `stack.sh up`.

Pausing jobs when the disk is nearly full is planned, not built.

## Knowledge base indexing

Adding a document to a collection creates a `knowledge.ingest` job on the
`cpu-default` queue. The job reads the file (or fetches the URL), parses it,
splits it into chunks, and sends them to the `embed` service; search uses
`rerank`. The document's status becomes `ready` or `failed` with an error
message (`GET /api/knowledge/documents/{id}`).

| Symptom | Cause | Fix |
| --- | --- | --- |
| `failed` with a connection error, or `embed`/`rerank` unhealthy | The embedding service is down or still starting. | `stack.sh ps embed rerank` (`embed-cpu rerank-cpu` in CPU mode) and their logs. After fixing, re-index: `POST /api/knowledge/documents/{id}/reindex`. |
| `embed` / `rerank` log that the model cannot be found or loaded | The model files are missing from `/srv/virelo/models/BAAI/`. The services run with `HF_HUB_OFFLINE=1` and never download. `update.sh` does not download newly required models. | `sudo ./install.sh` with your original flags downloads missing models and starts the stack. |
| `embed` / `rerank` cannot read the model directory | The files are not readable by UID 10001, for example after copying them as root. | `sudo chown -R 10001:10001 /srv/virelo/models` |
| `failed`: unsupported document | The format is not supported. | Supported: PDF, DOCX, PPTX, XLSX, HTML, Markdown, CSV, JSON, plain text. |
| `failed`: "No text found in the document." | The file has no extractable text, for example a scanned PDF that is only images. | Use a file with a text layer. |
| `failed`: "The page is larger than 20 MB." | URL sources are limited to 20 MB; stored files to 200 MB. | Use a smaller source. |
| URL source refused | The URL fetcher accepts only public addresses (the same SSRF guard as the chat tool). | Expected for internal addresses. |

Note: the knowledge base is new and is not yet listed as verified in
[IMPLEMENTATION_STATUS.md](../IMPLEMENTATION_STATUS.md).

## Jobs stuck in `queued` or `running`

Long-running work (document indexing, model downloads) runs as jobs. Each
job is a Temporal workflow `job-<job id>` on the main task queue
`virelo-main`. Its first step marks the job `running`; the work itself then
runs on the job kind's **resource queue**, served by the same `worker`
container with a fixed concurrency:

| Queue | Concurrency | Used by |
| --- | --- | --- |
| `cpu-default` | 8 | `knowledge.ingest` |
| `downloads` | 1 | `models.install` |
| `gpu1-embed` | 4 | (reserved) |
| `gpu1-speech` | 2 | (planned speech jobs) |
| `gpu1-media` | 1 | (planned image and video jobs) |
| `cpu-media` | 2 | (planned) |

`GET /api/jobs/queues/info` lists the queues.

| Symptom | Cause | Fix |
| --- | --- | --- |
| Job stays `queued` | No worker is polling `virelo-main`: the `worker` container is down, unhealthy or restarting. | `stack.sh ps worker`; `stack.sh logs --tail 80 worker` should show "worker started: virelo-main + queues …". `stack.sh up -d worker`. The job continues once a worker is back. |
| Job is `running` at 0 % for a long time | It is waiting for a free slot on its resource queue. Model downloads run one at a time. | Wait. In `/ops/temporal`, open `job-<job id>` to see what it waits for. |
| A job fails right away with "The job system is unavailable right now" (503) | Temporal was down when the job was created; the job is marked `failed`. | Check `stack.sh ps temporal`, then try again. |
| A job was running when the worker crashed | Its activity is retried after its 3-minute heartbeat timeout. | Nothing to do. |
| **Admin → Models**: a model stays `queued` or `downloading` and **Install** says "already being installed" | The install job failed to start or was lost, leaving the model's status behind. | Check the job first. If no job is running for it, reset the status: `stack.sh exec -T postgres psql -U virelo -d virelo -c "UPDATE ai_models SET status = 'available' WHERE id = '<model id>'"` |

The model catalog's install status is re-checked against the files on disk
each time the `migrate` job runs (every `stack.sh up`) and on
`GET /api/admin/models?sync=true`.

## Backups and restore

| Symptom | Cause | Fix |
| --- | --- | --- |
| `doctor.sh`: `backup` "no backup yet" or "last successful backup …h ago" (over 36 h) | The timer is not installed, or backups are failing. | `systemctl list-timers virelo-backup.timer`; `sudo journalctl -u virelo-backup`; run `sudo ./backup.sh` by hand to see the error. |
| `backup.sh`: "pg_dump of … failed (is the stack running? ./doctor.sh)" | Backups dump from the running `postgres` container. | Start the stack, then back up. |
| `restore.sh`: "backup password … missing" | `/srv/virelo/secrets/restic.password` is not there. | Put your saved copy there (owner root, mode 600). Without it the backups cannot be read. |

More: [BACKUP_AND_RESTORE.md](BACKUP_AND_RESTORE.md).

## Updates

See [UPGRADE_GUIDE.md](UPGRADE_GUIDE.md#when-an-update-fails).
