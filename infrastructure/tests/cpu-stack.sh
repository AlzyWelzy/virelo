#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# A throwaway CPU-mode stack beside a running (GPU) install, to test CPU mode without a second machine.
# Compose project virelo-cpu, data in $VIRELO_CPU_TEST_DIR (default ~/virelo-cputest), front door on
# 127.0.0.1:8090. The configuration is written with the installer's own helpers (lib.sh, gpu.sh) and the CPU
# llm.env install.sh writes, with fresh throwaway secrets; models are shared with the install at
# $VIRELO_MODELS_DIR (default /srv/virelo/models; download the CPU GGUF there first, docs/CPU_SETUP.md).
# Run as a docker-group user, no root needed.
# With VIRELO_CPU_TEST_RELEASE=1.2.3 at setup, the stack runs that release's signed images instead of local builds:
# `up` verifies and pulls them with the installer's own code (images.sh). Put cosign (images.sh's pinned
# version) on PATH first; the installer would install it to /usr/local/bin, which needs root.
#
#   cpu-stack.sh setup              write the configuration
#   cpu-stack.sh up                 start the CPU services and wait until healthy
#   cpu-stack.sh e2e ARGS           run backend tests against it, e.g. tests/e2e/test_m1_flow.py
#   cpu-stack.sh ps|logs|exec|run   docker compose passthrough
#   cpu-stack.sh down | purge       stop it | stop it and delete its data
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
export VIRELO_DATA_DIR=${VIRELO_CPU_TEST_DIR:-$HOME/virelo-cputest}
export VIRELO_ENV_FILE=$VIRELO_DATA_DIR/config/virelo.env
MODELS=${VIRELO_MODELS_DIR:-/srv/virelo/models}
cd "$ROOT"
# shellcheck source=/dev/null
source infrastructure/install/lib.sh
# shellcheck source=/dev/null
source infrastructure/install/gpu.sh
# shellcheck source=/dev/null
source infrastructure/install/images.sh
export VIRELO_ROOT=$ROOT
SERVICES=(socket-proxy traefik postgres valkey seaweedfs temporal-schema temporal temporal-namespace
          llm-cpu embed-cpu rerank-cpu egress migrate api worker searxng browser)

dc() {
  local files=(-f compose.yaml)
  if [[ -s $VIRELO_ENV_FILE ]] && release_mode; then
    files+=(-f compose.release.yaml)
    [[ ${1:-} =~ ^(up|create)$ ]] && set -- "$1" --no-build "${@:2}"  # `run` has no --no-build
  fi
  docker compose --project-directory "$ROOT" "${files[@]}" -f "$VIRELO_DATA_DIR/override.yaml" \
    --profile cpu --env-file "$VIRELO_ENV_FILE" -p virelo-cpu "$@"
}

setup() {
  mkdir -p "$VIRELO_DATA_DIR"/{config,secrets,data/postgres,data/valkey,objects,backups,logs,projects}
  [[ -e $VIRELO_DATA_DIR/models ]] || ln -s "$MODELS" "$VIRELO_DATA_DIR/models"
  touch "$VIRELO_ENV_FILE"; chmod 600 "$VIRELO_ENV_FILE"
  # Throwaway secrets, readable by the app containers (UID 10001 is not in this user's groups, hence o+r).
  chmod 755 "$VIRELO_DATA_DIR/secrets"
  [[ -s $VIRELO_DATA_DIR/secrets/master.key ]] || head -c 32 /dev/urandom | base64 >"$VIRELO_DATA_DIR/secrets/master.key"
  [[ -s $VIRELO_DATA_DIR/secrets/sandboxd.token ]] || random_secret 40 48 >"$VIRELO_DATA_DIR/secrets/sandboxd.token"
  touch "$VIRELO_DATA_DIR/secrets/hf_token"
  chmod 644 "$VIRELO_DATA_DIR"/secrets/*
  # The same keys and defaults as install.sh's prepare_data_dirs/write_config, CPU branch.
  env_default VIRELO_DATA_DIR "$VIRELO_DATA_DIR"
  env_set VIRELO_PUBLIC_URL http://localhost:8090
  env_set VIRELO_HTTP_PORT 8090
  env_default POSTGRES_PASSWORD "$(random_secret)"
  env_default VIRELO_DB_APP_PASSWORD "$(random_secret)"
  env_default VIRELO_SESSION_SECRET "$(random_secret 48 64)"
  env_default SEAWEEDFS_ACCESS_KEY virelo
  env_default SEAWEEDFS_SECRET_KEY "$(random_secret)"
  env_default GRAFANA_ADMIN_PASSWORD "$(random_secret 18 24)"
  env_default VIRELO_RECOVERY_TOKEN "$(random_secret 48 64)"
  env_set VIRELO_DOCKER_GID "$(stat -c %g /var/run/docker.sock)"
  env_default VIRELO_SIGNUP_MODE approval
  env_set VIRELO_CPU_ONLY 1
  # Its own outbound subnet, so its egress proxy's fixed address does not clash with the live stack's.
  env_set VIRELO_OUTBOUND_SUBNET 10.253.52.0/24
  env_set VIRELO_EGRESS_IP 10.253.52.53
  env_set VIRELO_PROFILES cpu
  env_set VIRELO_GPU_COUNT 0
  env_set VIRELO_MEDIA_MODELS 0
  env_set VIRELO_INITIAL_ADMIN_EMAIL admin@cputest.example.com
  apply_cpu_settings
  if [[ -n ${VIRELO_CPU_TEST_RELEASE:-} ]]; then use_release "$VIRELO_CPU_TEST_RELEASE"; else env_set VIRELO_IMAGE_TAG ""; fi
  local s3=$VIRELO_DATA_DIR/config/seaweedfs-s3.json
  jq -n --arg a "$(env_get SEAWEEDFS_ACCESS_KEY)" --arg s "$(env_get SEAWEEDFS_SECRET_KEY)" \
    '{identities:[{name:"virelo",credentials:[{accessKey:$a,secretKey:$s}],actions:["Admin","Read","Write","List","Tagging"]}]}' >"$s3"
  chmod 644 "$s3"
  # Exactly the llm.env install.sh writes in CPU mode.
  cat >"$VIRELO_DATA_DIR/config/llm.env" <<'LLM'
# CPU mode: a small GGUF model served by llama.cpp
VIRELO_LLM_GGUF=/models/ggml-org/Qwen3.5-4B-GGUF/Qwen3.5-4B-Q4_K_M.gguf
VIRELO_LLM_MAX_LEN=8192
# Thinking off: on a CPU it makes short answers take a minute or more and can use up the whole reply budget.
# Remove this line for more careful (much slower) answers, e.g. arithmetic.
VIRELO_LLM_ARGS="--reasoning off"
LLM
  chmod 644 "$VIRELO_DATA_DIR/config/llm.env"
  # Test-only override: give the CPU model 8 of the server's 16 threads (nproc, and so -t, sees 8) so the live
  # stack keeps the rest; the embedding models stay read-only on the shared models directory.
  # Isolation from the live stack on the same Docker host: compose.yaml gives its networks fixed names
  # (virelo_backend, ...) and Traefik finds containers by the label virelo.stack=virelo, so without this the
  # test containers would join the live networks (two `postgres` on one DNS name) and the live Traefik would
  # route visitors to the test API. Every network gets a virelo-cpu_ name, and the test Traefik only sees
  # containers labelled virelo.stack=virelo-cpu.
  cat >"$VIRELO_DATA_DIR/override.yaml" <<'YAML'
networks:
  edge: { name: virelo-cpu_edge }
  web: { name: virelo-cpu_web }
  backend: { name: virelo-cpu_backend }
  outbound: { name: virelo-cpu_outbound }
  socket: { name: virelo-cpu_socket }
  research: { name: virelo-cpu_research }
  sandbox: { name: virelo-cpu_sandbox }
  sandbox-docker: { name: virelo-cpu_sandbox_docker }
  egress: { name: virelo-cpu_egress }
  ops: { name: virelo-cpu_ops }
  recovery-socket: { name: virelo-cpu_recovery_socket }
services:
  llm-cpu:
    cpuset: "8-15"
  sandboxd:
    # its own owner label: the test sandboxd must never reap the live sandboxes or sweep their networks
    environment: { SANDBOX_OWNER: virelo-cpu }
  api:
    labels: { virelo.stack: virelo-cpu }
  gateway:
    labels: { virelo.stack: virelo-cpu }
  traefik:
    labels: { virelo.stack: virelo-cpu }
    command:
      - --entrypoints.web.address=:8000
      - --entrypoints.web.forwardedHeaders.insecure=true
      - --entrypoints.web.http.aliasHeadersStrategy=delete
      - --global.checkNewVersion=false
      - --global.sendAnonymousUsage=false
      - --entrypoints.web.transport.respondingTimeouts.readTimeout=0
      - --providers.docker=true
      - --providers.docker.endpoint=tcp://socket-proxy:2375
      - --providers.docker.exposedByDefault=false
      - --providers.docker.network=virelo-cpu_web
      - --providers.docker.constraints=Label(`virelo.stack`,`virelo-cpu`)
      - --ping=true
      - --accesslog=true
      - --accesslog.format=json
      - --log.level=INFO
YAML
  # Data directories as the containers expect them (postgres and valkey take ownership themselves when started
  # as root; seaweedfs writes to objects/).
  docker run --rm -v "$VIRELO_DATA_DIR:/d" alpine:3.22 sh -c 'chown 999:999 /d/data/valkey && chmod 777 /d/objects'
  echo "setup done: $VIRELO_DATA_DIR"
}

case "${1:-}" in
  setup) setup ;;
  up)
    # verify_release_images lists images with compose config only (project virelo, nothing is started).
    if release_mode; then verify_release_images; fi
    dc up -d --wait --wait-timeout 1200 "${SERVICES[@]}" ;;
  ps)    dc ps --format '{{.Service}}\t{{.Status}}' ;;
  logs)  shift; dc logs "$@" ;;
  exec)  shift; dc exec "$@" ;;
  run)   shift; dc run "$@" ;;
  e2e)
    shift
    VIRELO_DATABASE_OWNER_URL="postgresql+psycopg://virelo:$(env_get POSTGRES_PASSWORD)@postgres:5432/virelo"
    export VIRELO_DATABASE_OWNER_URL
    dc run --rm --no-deps --user 0 -e VIRELO_DATABASE_OWNER_URL -v "$ROOT/backend/tests:/app/tests" api \
      sh -c 'uv pip install -q pytest pytest-asyncio >/dev/null 2>&1 && pytest -q -p no:cacheprovider -W ignore "$@"' _ "$@" ;;
  down)  dc down ;;
  # The data directory holds files owned by container users (postgres, valkey), so remove it from a container.
  purge) dc down -v; docker run --rm -v "$(dirname "$VIRELO_DATA_DIR"):/d" alpine:3.22 rm -rf "/d/$(basename "$VIRELO_DATA_DIR")" ;;
  *) echo "usage: $0 setup|up|ps|logs|exec|run|e2e|down|purge" >&2; exit 2 ;;
esac
