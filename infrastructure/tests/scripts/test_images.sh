#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# images.sh and models.sh: image references, the docker-pull fallback, release images, media model choice.
source "$(dirname "$0")/assert.sh"
t_sandbox
source "$(dirname "$0")/../../install/lib.sh"
source "$(dirname "$0")/../../install/images.sh"
source "$(dirname "$0")/../../install/models.sh"
set +e

parse() { oci_parse "$1"; echo "$OCI_REGISTRY $OCI_REPO $OCI_REFERENCE"; }
t_eq "registry-1.docker.io library/traefik v3.8.0" "$(parse traefik:v3.8.0)" "official image"
t_eq "registry-1.docker.io chrislusf/seaweedfs 4.56" "$(parse chrislusf/seaweedfs:4.56)" "Docker Hub user image"
t_eq "ghcr.io ggml-org/llama.cpp server-b12973" "$(parse ghcr.io/ggml-org/llama.cpp:server-b12973)" "ghcr image"
t_eq "ghcr.io a/virelo-backend sha256:abc" "$(parse ghcr.io/a/virelo-backend@sha256:abc)" "digest reference"
t_eq "localhost:5000 x/y latest" "$(parse localhost:5000/x/y)" "registry with port, default tag"
t_eq "registry-1.docker.io library/alpine latest" "$(parse alpine)" "bare name"

t_eq docker.io/library/traefik:v3.8.0 "$(oci_full_name traefik:v3.8.0)" "qualified official image"
t_eq docker.io/grafana/grafana:13.0.14 "$(oci_full_name grafana/grafana:13.0.14)" "qualified Docker Hub image"
t_eq ghcr.io/a/b:1 "$(oci_full_name ghcr.io/a/b:1)" "already qualified"
t_eq 1.2.3 "$(normalize_version v1.2.3)" "strip v"
t_eq 1.2.3-rc.1 "$(normalize_version 1.2.3-rc.1)" "pre-release"
(normalize_version latest >/dev/null 2>&1); t_not "refuses non-versions" test $? -eq 0
t_eq "https://github.com/AlzyWelzy/virelo/.github/workflows/release.yml@refs/tags/v1.2.3" "$(release_identity 1.2.3)" "signing identity"
use_release v2.0.1 >/dev/null
t_eq 2.0.1 "$(env_get VIRELO_IMAGE_TAG)" "use_release sets the tag"
t_eq ghcr.io/alzywelzy "$(env_get VIRELO_IMAGE_REGISTRY)" "default registry is the lower-cased owner"
env_set VIRELO_IMAGE_TAG ""

# pull_image: docker pull first; the resumable download only when it fails or hangs.
LOG=$T_TMP/calls; : >"$LOG"
oci_pull_resumable() { echo "oci $*" >>"$LOG"; }
t_stub docker 'case $1 in image) exit 1 ;; pull) echo "pull $*" >>'"$LOG"'; exit ${DOCKER_PULL_RC:-0} ;; tag) echo "tag $2 $3" >>'"$LOG"' ;; esac'
pull_image traefik:v3.8.0
t_eq "pull pull -q traefik:v3.8.0" "$(cat "$LOG")" "docker pull works: no fallback"
: >"$LOG"; DOCKER_PULL_RC=1 pull_image traefik:v3.8.0 2>/dev/null
t_eq $'pull pull -q traefik:v3.8.0\noci traefik:v3.8.0 traefik:v3.8.0' "$(cat "$LOG")" "failed pull falls back"
: >"$LOG"; pull_image "ghcr.io/a/virelo-web@sha256:1" "ghcr.io/a/virelo-web:1.0.0"
t_eq $'pull pull -q ghcr.io/a/virelo-web@sha256:1\ntag ghcr.io/a/virelo-web@sha256:1 ghcr.io/a/virelo-web:1.0.0' "$(cat "$LOG")" "pull by digest, then tag"
t_stub docker 'case $1 in image) exit 1 ;; pull) sleep 20 ;; esac'
: >"$LOG"; start=$SECONDS
VIRELO_PULL_TIMEOUT=1 pull_image grafana/grafana:13.0.14 2>/dev/null
t_eq "oci grafana/grafana:13.0.14 grafana/grafana:13.0.14" "$(cat "$LOG")" "hanging pull times out and falls back"
(( SECONDS - start < 15 )); t_ok "the timeout is enforced" test $? -eq 0
unset -f oci_pull_resumable; source "$(dirname "$0")/../../install/images.sh"
rm -f "$T_TMP/bin/docker"; hash -r

# media models: on by default only with enough disk; explicit choices win.
t_eq yes "$(media_decision auto 200 0)" "auto, plenty of disk"
t_eq no-disk "$(media_decision auto 100 0)" "auto, not enough disk (needs download + margin)"
t_eq yes "$(media_decision auto 40 95)" "auto, mostly downloaded already"
t_eq yes "$(media_decision 1 110 0)" "forced on, enough for the download itself"
t_eq no-disk "$(media_decision 1 50 0)" "forced on, cannot fit"
t_eq no "$(media_decision 0 900 0)" "turned off"
t_eq 16 "$(media_scripts_hash | tr -d '\n' | wc -c | tr -d ' ')" "media scripts hash"
CPU_ONLY=1 pull_media_models; t_ok "CPU mode never downloads media models" test $? -eq 0

# compose.release.yaml swaps every locally built image for a release image that compose will not pull.
if docker compose version >/dev/null 2>&1; then
  for k in POSTGRES_PASSWORD VIRELO_DB_APP_PASSWORD SEAWEEDFS_SECRET_KEY GRAFANA_ADMIN_PASSWORD VIRELO_SESSION_SECRET; do env_set "$k" x; done
  env_set VIRELO_IMAGE_TAG 1.2.3; env_set VIRELO_PROFILES gpu
  cfg=$(compose config --format json 2>/dev/null)
  t_eq "" "$(jq -r '.services[] | select(.build != null) | .image' <<<"$cfg")" "release mode builds nothing"
  t_eq "admin api browser comfyui egress gateway migrate recovery sandbox-image sandboxd speech web worker " \
    "$(jq -r '.services | to_entries[] | select(.value.image | startswith("ghcr.io/alzywelzy/virelo-")) | .key' <<<"$cfg" | LC_ALL=C sort | tr '\n' ' ')" \
    "release images for every Virelo service"
  t_eq "never" "$(jq -r '[.services[] | select(.image | startswith("ghcr.io/alzywelzy/")) | .pull_policy] | unique | join(",")' <<<"$cfg")" "compose never pulls them itself"
  t_eq "ghcr.io/alzywelzy/virelo-backend:1.2.3" "$(backend_image)" "models are downloaded with the release backend image"
  env_set VIRELO_IMAGE_TAG ""
  t_eq "virelo/backend:local" "$(backend_image)" "source mode uses the local build"
  t_eq "" "$(compose config --format json | jq -r '.services[] | select(.build == null) | .image' | grep -E ':(latest|server)$')" "no floating third-party tags"
  bases=$(build_base_images | tr '\n' ' ')
  for img in python:3.12-slim node:22-alpine python:3.12.16-slim-trixie pytorch/pytorch:2.15.0-cuda13.2-cudnn9-runtime; do
    t_contains " $img " " $bases" "base image $img found"
  done
  for stage in base deps build runtime final test; do
    [[ " $bases" != *" $stage "* ]]; t_eq 0 $? "build stage $stage is not a base image"
  done
else
  t_skip "docker compose not available: compose.release.yaml tests"
fi

# For real: the resumable download of a small public image, loaded into the local Docker daemon.
if [[ ${VIRELO_TEST_NETWORK:-0} == 1 ]] && docker info >/dev/null 2>&1; then
  for ref in "busybox:1.37.0" "ghcr.io/containerd/busybox:1.36"; do
    name="vdev-release-test/$(tr '/:.' '___' <<<"$ref"):t"
    docker image rm -f "$name" >/dev/null 2>&1
    VIRELO_OCI_CACHE=$T_TMP/oci oci_pull_resumable "$ref" "$name"
    t_ok "resumable download of $ref" eval "docker image inspect '$name' >/dev/null"
    t_ok "$ref runs" docker run --rm --name "vdev-release-test-$$" --network none --platform "linux/$(oci_platform_arch)" "$name" true
    docker image rm -f "$name" >/dev/null 2>&1
  done
  digest=$(oci_resolve_digest busybox:1.37.0)
  t_eq yes "$([[ $digest == sha256:* ]] && echo yes)" "digest of a tag ($digest)"
else
  t_skip "network test (VIRELO_TEST_NETWORK=1 and a Docker daemon)"
fi
t_done
