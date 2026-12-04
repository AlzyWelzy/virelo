# SPDX-License-Identifier: AGPL-3.0-or-later
# Container images for install.sh and update.sh:
#   - pull_image: `docker pull` with a time limit, then a resumable HTTP/1.1 download as a fallback
#     (large layers from ghcr.io and CDNs can fail with HTTP/2 stream errors and make `docker pull` hang);
#   - release images: verify the cosign signature of Virelo's published images before using them.
# Sourced after lib.sh. Needs curl, jq, sha256sum and tar (install.sh installs them).
# shellcheck shell=bash

VIRELO_PULL_TIMEOUT=${VIRELO_PULL_TIMEOUT:-1800}   # seconds for one `docker pull` before the fallback
VIRELO_RELEASE_REPO=${VIRELO_RELEASE_REPO:-AlzyWelzy/virelo}
OCI_ACCEPT='application/vnd.oci.image.index.v1+json,application/vnd.docker.distribution.manifest.list.v2+json,application/vnd.oci.image.manifest.v1+json,application/vnd.docker.distribution.manifest.v2+json'
# cosign (Apache-2.0) for signature checks, pinned with its published checksums.
COSIGN_VERSION=v3.1.6
COSIGN_SHA256_amd64=318a99ade4156a0c4113aa983b46c0a0830fa7896a096c63121ee47b610a94c6
COSIGN_SHA256_arm64=bbb2ebc765f483cf9fac42da8763dddc2b55b350ee12ea0c44a520a6d6d52334

# ------------------------------------------------------------------ image references
# oci_parse REF: sets OCI_REGISTRY (API host), OCI_REPO, OCI_REFERENCE (tag or digest).
oci_parse() {
  local ref=$1 first rest
  OCI_REFERENCE=latest
  if [[ $ref == *@* ]]; then OCI_REFERENCE=${ref#*@}; ref=${ref%%@*}
  elif [[ ${ref##*/} == *:* ]]; then OCI_REFERENCE=${ref##*:}; ref=${ref%:*}; fi
  first=${ref%%/*}; rest=${ref#*/}
  if [[ $ref == */* && ( $first == *.* || $first == *:* || $first == localhost ) ]]; then
    OCI_REGISTRY=$first; OCI_REPO=$rest
  else
    OCI_REGISTRY=registry-1.docker.io; OCI_REPO=$ref
    [[ $OCI_REPO == */* ]] || OCI_REPO=library/$OCI_REPO
  fi
  [[ $OCI_REGISTRY == docker.io ]] && OCI_REGISTRY=registry-1.docker.io
  return 0
}

# oci_full_name NAME -> the fully qualified name (docker.io/library/traefik:v3.8.0). `docker load` stores the
# name from the archive as is, and Docker's containerd image store only finds qualified names.
oci_full_name() {
  local n=$1 first=${1%%/*}
  if [[ $n == */* && ( $first == *.* || $first == *:* || $first == localhost ) ]]; then echo "$n"
  elif [[ $n == */* ]]; then echo "docker.io/$n"
  else echo "docker.io/library/$n"; fi
}

oci_platform_arch() {
  case $(uname -m) in x86_64) echo amd64 ;; aarch64|arm64) echo arm64 ;; *) uname -m ;; esac
}

# oci_token: an anonymous pull token for OCI_REPO, from the registry's WWW-Authenticate challenge.
oci_token() {
  local hdr realm service
  hdr=$(curl -sS --http1.1 --max-time 30 -o /dev/null -D - "https://$OCI_REGISTRY/v2/" | tr -d '\r' \
    | grep -i '^www-authenticate:' | head -1) || true
  [[ $hdr == *Bearer* ]] || { echo ""; return 0; }   # registry without token auth
  realm=$(sed -n 's/.*realm="\([^"]*\)".*/\1/p' <<<"$hdr")
  service=$(sed -n 's/.*service="\([^"]*\)".*/\1/p' <<<"$hdr")
  curl -fsS --http1.1 --max-time 30 -G "$realm" ${service:+--data-urlencode "service=$service"} \
    --data-urlencode "scope=repository:$OCI_REPO:pull" | jq -r '.token // .access_token // empty'
}

_oci_curl() { # _oci_curl TOKEN ARGS...
  local tok=$1; shift
  local auth=(); [[ -n $tok ]] && auth=(-H "Authorization: Bearer $tok")
  curl -fsSL --http1.1 --connect-timeout 20 --retry 5 --retry-delay 3 "${auth[@]}" "$@"
}

# oci_resolve_digest REF -> the manifest digest (sha256:...) the tag points to now
oci_resolve_digest() {
  oci_parse "$1"
  [[ $OCI_REFERENCE == sha256:* ]] && { echo "$OCI_REFERENCE"; return 0; }
  local tok; tok=$(oci_token)
  _oci_curl "$tok" -I -H "Accept: $OCI_ACCEPT" "https://$OCI_REGISTRY/v2/$OCI_REPO/manifests/$OCI_REFERENCE" \
    | tr -d '\r' | awk 'tolower($1)=="docker-content-digest:"{print $2}' | tail -1
}

# oci_pull_resumable REF [NAME]: download REF blob by blob over HTTP/1.1 (each blob resumable with
# `curl -C -` and checked against its digest), assemble an OCI image layout and `docker load` it as NAME
# (default REF; required when REF is a digest). Partial downloads survive a failed run in
# $VIRELO_DATA_DIR/cache/oci and are resumed next time.
oci_pull_resumable() {
  local ref=$1 name=${2:-$1} tok arch cache work top man mdig mt b f attempt size
  [[ $name == *@* ]] && fail "oci_pull_resumable: a tag name is needed to load $ref"
  oci_parse "$ref"; arch=$(oci_platform_arch)
  tok=$(oci_token)
  cache=${VIRELO_OCI_CACHE:-$VIRELO_DATA_DIR/cache/oci}
  mkdir -p "$cache/blobs/sha256"; chmod 700 "$cache"
  work=$(mktemp -d "$cache/pull.XXXXXX")
  top=$work/top.json
  _oci_curl "$tok" -H "Accept: $OCI_ACCEPT" -o "$top" "https://$OCI_REGISTRY/v2/$OCI_REPO/manifests/$OCI_REFERENCE" \
    || { rm -rf "$work"; warn "cannot read the manifest of $ref"; return 1; }
  if [[ $OCI_REFERENCE == sha256:* && "sha256:$(sha256sum "$top" | cut -d' ' -f1)" != "$OCI_REFERENCE" ]]; then
    rm -rf "$work"; warn "manifest of $ref does not match its digest"; return 1
  fi
  mt=$(jq -r '.mediaType // ""' "$top")
  man=$work/manifest.json
  if [[ $mt == *index* || $mt == *list* ]] || jq -e '.manifests' "$top" >/dev/null 2>&1; then
    local dig
    dig=$(jq -r --arg a "$arch" '[.manifests[] | select(.platform.os=="linux" and .platform.architecture==$a)][0].digest // empty' "$top")
    [[ -n $dig ]] || { rm -rf "$work"; warn "$ref has no linux/$arch image"; return 1; }
    _oci_curl "$tok" -H "Accept: $OCI_ACCEPT" -o "$man" "https://$OCI_REGISTRY/v2/$OCI_REPO/manifests/$dig" \
      || { rm -rf "$work"; return 1; }
    [[ "sha256:$(sha256sum "$man" | cut -d' ' -f1)" == "$dig" ]] || { rm -rf "$work"; warn "manifest digest mismatch for $ref"; return 1; }
  else
    cp "$top" "$man"
  fi
  mdig=sha256:$(sha256sum "$man" | cut -d' ' -f1)
  mt=$(jq -r '.mediaType // "application/vnd.oci.image.manifest.v1+json"' "$man")
  mkdir -p "$work/layout/blobs/sha256"
  cp "$man" "$work/layout/blobs/sha256/${mdig#sha256:}"
  for b in $(jq -r '.config.digest, .layers[].digest' "$man"); do
    f=$cache/blobs/sha256/${b#sha256:}
    if [[ ! -f $f || "sha256:$(sha256sum "$f" | cut -d' ' -f1)" != "$b" ]]; then
      for attempt in $(seq 1 30); do
        _oci_curl "$tok" -C - -o "$f.part" "https://$OCI_REGISTRY/v2/$OCI_REPO/blobs/$b" && break
        # A token expires after a few minutes; a long download needs a fresh one.
        (( attempt % 3 == 0 )) && tok=$(oci_token)
        sleep 3
      done
      if [[ "sha256:$(sha256sum "$f.part" 2>/dev/null | cut -d' ' -f1)" != "$b" ]]; then
        rm -f "$f.part"; rm -rf "$work"; warn "download of $b ($ref) failed or is corrupt"; return 1
      fi
      mv "$f.part" "$f"
    fi
    ln -f "$f" "$work/layout/blobs/sha256/${b#sha256:}" 2>/dev/null || cp "$f" "$work/layout/blobs/sha256/${b#sha256:}"
  done
  echo '{"imageLayoutVersion":"1.0.0"}' >"$work/layout/oci-layout"
  size=$(stat -c %s "$man")
  # The platform comes from the image config; Docker's containerd image store needs it to find the image.
  local platform; platform=$(jq -c '{architecture, os} + (if .variant then {variant} else {} end)' \
    "$cache/blobs/sha256/$(jq -r '.config.digest' "$man" | cut -d: -f2)")
  jq -n --arg mt "$mt" --arg d "$mdig" --argjson s "$size" --arg n "$(oci_full_name "$name")" --arg t "${name##*:}" --argjson p "$platform" \
    '{schemaVersion:2, manifests:[{mediaType:$mt, digest:$d, size:$s, platform:$p,
      annotations:{"io.containerd.image.name":$n, "org.opencontainers.image.ref.name":$t}}]}' \
    >"$work/layout/index.json"
  tar -C "$work/layout" -cf - oci-layout index.json blobs | docker load >/dev/null \
    || { rm -rf "$work"; warn "docker load of $ref failed"; return 1; }
  docker image inspect "$name" >/dev/null 2>&1 || { rm -rf "$work"; warn "$name missing after docker load"; return 1; }
  # Loaded: the layer files are no longer needed.
  for b in $(jq -r '.config.digest, .layers[].digest' "$man"); do rm -f "$cache/blobs/sha256/${b#sha256:}"; done
  rm -rf "$work"
}

# pull_image REF [NAME]: make REF available locally (as NAME if given). `docker pull` first, limited to
# VIRELO_PULL_TIMEOUT seconds; if that fails or hangs, the resumable download above.
pull_image() {
  local ref=$1 name=${2:-}
  if [[ -z $name ]] && docker image inspect "$ref" >/dev/null 2>&1; then return 0; fi
  if timeout --kill-after=30 "$VIRELO_PULL_TIMEOUT" docker pull -q "$ref" >/dev/null 2>&1; then
    [[ -z $name ]] || docker tag "$ref" "$name"
    return 0
  fi
  warn "docker pull $ref failed or took longer than ${VIRELO_PULL_TIMEOUT}s; downloading it resumably over HTTP/1.1"
  oci_pull_resumable "$ref" "${name:-$ref}"
}

# refresh_image REF: fetch the newest REF (a base image tag can move). If `docker pull` fails or hangs, keep
# a local copy when there is one, otherwise download it resumably.
refresh_image() {
  local ref=$1
  timeout --kill-after=30 "$VIRELO_PULL_TIMEOUT" docker pull -q "$ref" >/dev/null 2>&1 && return 0
  if docker image inspect "$ref" >/dev/null 2>&1; then
    warn "could not refresh $ref; building with the local copy"; return 0
  fi
  warn "docker pull $ref failed or took longer than ${VIRELO_PULL_TIMEOUT}s; downloading it resumably over HTTP/1.1"
  oci_pull_resumable "$ref"
}

# The base images (FROM lines) of the Dockerfiles compose builds; build stages and ARG-based names skipped.
build_base_images() {
  local f
  compose config --format json \
    | jq -r '.services[] | select(.build != null) | "\(.build.context)/\(.build.dockerfile // "Dockerfile")"' | sort -u \
    | while IFS= read -r f; do
        [[ -f $f ]] || continue
        awk 'toupper($1) == "FROM" {
               img = ""; for (i = 2; i <= NF; i++) if ($i !~ /^--/) { img = $i; break }
               for (j = i + 1; j <= NF; j++) if (toupper($j) == "AS") stages[$(j + 1)] = 1
               if (img != "") from[img] = 1
             }
             END { for (x in from) if (!(x in stages) && x != "scratch" && x !~ /\$/) print x }' "$f"
      done | sort -u
}

# Images of the services to run that compose does not build, missing locally -> pull them.
pull_missing_images() {
  local img n=0
  while IFS= read -r img; do
    [[ -n $img ]] || continue
    docker image inspect "$img" >/dev/null 2>&1 && continue
    info "Pulling $img"
    pull_image "$img" || fail "could not download $img (see above). Check the network, then re-run."
    n=$((n + 1))
  done < <(compose config --format json | jq -r '.services[] | select(.build == null) | .image' | sort -u)
  (( n == 0 )) || ok "Downloaded $n image(s)"
}

# ------------------------------------------------------------------ released images (cosign)
ensure_cosign() {
  if have cosign && [[ $(cosign version 2>/dev/null | awk '/GitVersion/{print $2}') == "$COSIGN_VERSION" ]]; then return 0; fi
  local arch sum tmp
  arch=$(oci_platform_arch)
  case $arch in amd64) sum=$COSIGN_SHA256_amd64 ;; arm64) sum=$COSIGN_SHA256_arm64 ;; *) fail "no cosign build for $arch" ;; esac
  tmp=$(mktemp)
  curl -fsSL --retry 3 -o "$tmp" "https://github.com/sigstore/cosign/releases/download/$COSIGN_VERSION/cosign-linux-$arch" \
    || fail "could not download cosign $COSIGN_VERSION"
  [[ $(sha256sum "$tmp" | cut -d' ' -f1) == "$sum" ]] || { rm -f "$tmp"; fail "cosign download does not match its published checksum"; }
  install -m 755 "$tmp" /usr/local/bin/cosign; rm -f "$tmp"
  ok "Installed cosign $COSIGN_VERSION (checksum verified)"
}

# The identity that signs releases: the release workflow of the project repository, for that tag.
release_identity() { echo "https://github.com/$VIRELO_RELEASE_REPO/.github/workflows/release.yml@refs/tags/v$1"; }

normalize_version() { # v1.2.3 / 1.2.3 -> 1.2.3
  local v=${1#v}
  [[ $v =~ ^[0-9]+\.[0-9]+\.[0-9]+([-.][0-9A-Za-z.]+)?$ ]] || fail "not a release version: $1 (expected e.g. 1.2.3)"
  echo "$v"
}

# Every image compose would run from the release registry: verify its signature, pull it by the verified
# digest and tag it, so compose (pull_policy: never in compose.release.yaml) uses exactly that image.
verify_release_images() {
  local tag reg img digest n=0
  tag=$(env_get VIRELO_IMAGE_TAG); reg=$(env_get VIRELO_IMAGE_REGISTRY)
  [[ -n $tag && -n $reg ]] || fail "VIRELO_IMAGE_TAG/VIRELO_IMAGE_REGISTRY not set"
  ensure_cosign
  step "Verifying the signatures of Virelo $tag images"
  while IFS= read -r img; do
    [[ $img == "$reg/virelo-"* ]] || continue
    digest=$(oci_resolve_digest "$img")
    [[ $digest == sha256:* ]] || fail "$img not found in the registry"
    cosign verify --certificate-identity "$(release_identity "$tag")" \
      --certificate-oidc-issuer https://token.actions.githubusercontent.com \
      "${img%:*}@$digest" >/dev/null 2>&1 \
      || fail "$img@$digest: signature verification FAILED. Do not use these images; build from source instead (see docs/RELEASES.md)."
    ok "${img##*/} signed by $VIRELO_RELEASE_REPO release v$tag ($digest)"
    if [[ $(docker image inspect --format '{{join .RepoDigests " "}}' "$img" 2>/dev/null) != *"$digest"* ]]; then
      pull_image "${img%:*}@$digest" "$img" || fail "could not download $img"
    fi
    n=$((n + 1))
  done < <(compose config --images | sort -u)
  (( n > 0 )) || fail "no images from $reg in the compose configuration"
}

use_release() { # use_release VERSION: switch this installation to the signed release images
  local v; v=$(normalize_version "$1")
  env_set VIRELO_IMAGE_TAG "$v"
  env_default VIRELO_IMAGE_REGISTRY "ghcr.io/$(tr '[:upper:]' '[:lower:]' <<<"${VIRELO_RELEASE_REPO%%/*}")"
}

# The backend image (used to download models): the release image, or the local build.
backend_image() { compose config --format json | jq -r '.services.migrate.image'; }

ensure_backend_image() {
  if release_mode; then docker image inspect "$(backend_image)" >/dev/null 2>&1 || verify_release_images
  else compose build -q migrate; fi
}

# All images the stack needs: verified release images (release mode) or local builds, plus third-party ones.
prepare_images() { # prepare_images [--pull-base]: --pull-base refreshes the base images of local builds
  if release_mode; then verify_release_images
  else
    step "Building Virelo's images"
    # Base images are fetched here, with the time limit and fallback, rather than by `build --pull`,
    # which has neither and can hang on the same downloads.
    if [[ ${1:-} == --pull-base ]]; then
      local img; while IFS= read -r img; do refresh_image "$img" || fail "could not download $img"; done < <(build_base_images)
    fi
    compose build -q
  fi
  pull_missing_images
}
