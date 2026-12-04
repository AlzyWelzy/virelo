# Installation

`install.sh` prepares a Linux host and starts Virelo. It is idempotent:
every step checks the current state before changing anything, so you can
re-run it at any time (for example after changing a flag, or after the
reboot that a new NVIDIA driver needs).

## Requirements

| | Minimum | Notes |
| --- | --- | --- |
| OS | Ubuntu or Debian, x86_64 | Ubuntu is the tested distribution. Other architectures get a warning and are untested. |
| RAM | 16 GB | Below 15 GB the installer warns that only CPU mode with small models will work. |
| Disk | 60 GB free under `/srv/virelo` | Models, databases and backups. The installer warns below 60 GB. |
| GPU (optional) | NVIDIA, 24 GB for the default model | Detected with `lspci`. Without one, the installer switches to CPU mode. |
| Network | Outbound HTTPS during install | Ubuntu/Debian, Docker, NVIDIA and gVisor package repositories, container registries, Hugging Face. |

You need `sudo`. Run the installer as your normal user with `sudo`: it uses
`$SUDO_USER` as the account that owns the checkout and adds it to the
`docker` group. Membership of the `docker` group is equivalent to root.

## Install

```sh
git clone https://github.com/AlzyWelzy/virelo.git
cd virelo
sudo ./install.sh --public-url https://virelo.example.com --admin-email you@example.com
```

## Flags

| Flag | Meaning |
| --- | --- |
| `--public-url URL` | The URL people use to reach Virelo, such as `https://virelo.example.com`. Used in emailed links, for the Origin check on state-changing requests, and for the `Secure` cookie flag (set when the URL starts with `https://`). Default: `http://localhost:8080`. Re-run with a new value to change it. |
| `--admin-email EMAIL` | Create this account as the initial superadmin, or promote it if it exists, and print a one-time link to set its password. |
| `--hf-token-file FILE` | Copy a Hugging Face access token from `FILE` into `/srv/virelo/secrets/hf_token`. Afterwards you can delete `FILE`. Only needed for gated models. |
| `--install-nvidia-driver` | If an NVIDIA GPU is present and no driver is installed, install one (Ubuntu only), then stop and ask for a reboot (exit code 3). Run the same command again after rebooting. An existing driver is never replaced; if a driver package is installed but not loaded, the installer stops and asks you to fix it. |
| `--driver-package NAME` | Driver package for `--install-nvidia-driver`. Default: the newest `nvidia-driver-*-server-open` that the OS offers. |
| `--cpu-only` | Do not use GPUs even if present. Runs llama.cpp instead of vLLM and skips the NVIDIA steps. |
| `--host-only` | Prepare the host only (Docker, GPU runtime, gVisor, data directories, configuration); do not download models or start Virelo. |
| `--skip-stack` | Prepare the host and configuration but do not start containers. `update.sh` uses this to re-apply host configuration. |
| `-y`, `--yes` | Accepted for scripted installs. The installer asks no questions, so it changes nothing. |
| `-h`, `--help` | Show the help. |

## What the installer does

1. **Checks the machine:** OS, architecture, RAM, free disk; installs basic
   tools (`curl`, `jq`, `git`, `pciutils`, `openssl`, `rsync` and others);
   looks for an NVIDIA GPU.
2. **Docker:** installs Docker CE and the Compose plugin from Docker's
   repository (or the distribution's `docker.io` if Docker has no release
   for your OS version). Configures log rotation (20 MB × 5 files per
   container) and `live-restore`.
3. **NVIDIA driver** (GPU mode): keeps an existing driver. Installs one
   only with `--install-nvidia-driver`.
4. **NVIDIA Container Toolkit** (GPU mode): installs it, enables CDI
   (Container Device Interface) so containers get GPUs as
   `nvidia.com/gpu=<index>`, and tests `nvidia-smi` inside a container.
5. **gVisor:** installs `runsc` and registers it with Docker. Nothing uses
   it in M1; it is there for the planned code sandboxes (M5).
6. **Data directories and configuration** (see below): generates the
   database passwords, session secret, object storage keys, Grafana admin
   password and a 256-bit master encryption key. Writes the model
   configuration `llm.env`.
7. **Default model:** downloads it into `/srv/virelo/models` unless it is
   already there: `openai/gpt-oss-20b` (about 14 GB) in GPU mode, or the
   file `Qwen3.5-4B-Q4_K_M.gguf` from `ggml-org/Qwen3.5-4B-GGUF` in CPU mode
   (see [models.md](models.md#cpu-mode-llamacpp)).
8. **Starts the stack:** builds the Virelo images, starts every service and
   waits up to 15 minutes for all of them to become healthy (the first vLLM
   start is the slow part). Installs and enables `virelo.service`.
9. **Backups:** enables the daily `virelo-backup.timer` (see
   [operations.md](operations.md#backups)).
10. **Initial administrator:** runs `virelo-cli admin ensure` for
    `--admin-email`. With no email provider configured yet (the normal
    case on a fresh install), it prints the password setup link.

## After installing

1. Open the setup link printed at the end, set a password and sign in.
   No email provider is configured yet, so the link is printed (and kept
   in the outbox). If the link expires (after 7 days) before the password
   is set, get a new one; `--show-link` prints it even if email is
   configured by then:

   ```sh
   ./infrastructure/install/stack.sh exec api virelo-cli admin ensure --email you@example.com --show-link
   ```

2. Enable TOTP under **Settings → Security**. `/admin` and `/ops` stay
   closed to administrators until they do.
3. In the admin console, configure email and the sign-up mode
   ([administration.md](administration.md)).
4. Publish the site over HTTPS, for example with a Cloudflare Tunnel
   ([cloudflare-tunnel.md](cloudflare-tunnel.md)).
5. Run `./doctor.sh` and fix anything it reports.
6. Copy `/srv/virelo/secrets/restic.password` somewhere safe off the
   machine. Without it, backups cannot be restored.

## Data layout

Everything Virelo stores lives under `/srv/virelo` (override with the
`VIRELO_DATA_DIR` environment variable before installing).

```text
/srv/virelo/
├── config/                    configuration
│   ├── virelo.env             settings and generated passwords (root:docker, 0640)
│   ├── llm.env                which model to serve and how
│   └── seaweedfs-s3.json      object storage credentials
├── secrets/                   root:10001, 0750; readable only by the app containers
│   ├── master.key             256-bit master encryption key (base64)
│   ├── hf_token               Hugging Face token (may be empty)
│   └── restic.password        backup password (root only, 0600; created by backup.sh)
├── models/                    model weights, one folder per repo: <org>/<name>/
├── data/                      service state
│   ├── postgres/              Postgres cluster (virelo, temporal, temporal_visibility)
│   ├── valkey/                Valkey append-only file
│   ├── prometheus/            metrics, 30 days
│   ├── loki/                  logs, 30 days
│   └── grafana/               Grafana database
├── objects/                   SeaweedFS object storage
├── backups/                   restic repository (restic/) and status files
└── logs/                      owned by the install user; reserved for script output
```

`/srv/virelo/config/virelo.env` is read by `stack.sh` (Docker Compose),
not loaded whole into containers. `compose.yaml` passes each container only
the values it needs: the API and worker get the public URL, sign-up mode,
session secret, initial admin email, GPU count and the restricted
`virelo_app` database URL; only the one-off `migrate` job gets the
database owner credentials. Keys you may want to edit (then run
`./infrastructure/install/stack.sh up`):

| Key | Default | Meaning |
| --- | --- | --- |
| `VIRELO_PUBLIC_URL` | `http://localhost:8080` | Set by `--public-url` |
| `VIRELO_HTTP_PORT` | `8080` | Port Traefik listens on, on 127.0.0.1 only |
| `VIRELO_SIGNUP_MODE` | `approval` | Default sign-up mode; the admin console setting overrides it |
| `VIRELO_PROFILES` | `gpu` or `cpu` | Which inference profile runs |
| `VIRELO_LLM_GPU` | `0` (unset) | GPU index for vLLM |

Other backend settings, such as the per-turn agent limits and the session
lifetime, use the defaults in `backend/src/virelo/config.py`. Adding them to
`virelo.env` has no effect, because `compose.yaml` does not pass them to
the containers.

Do not change `POSTGRES_PASSWORD` after the first start: Postgres keeps the
owner password it was initialised with. (`VIRELO_DB_APP_PASSWORD` is
re-applied by the `migrate` job on every start.)

## Uninstalling

See [operations.md](operations.md#uninstall).
