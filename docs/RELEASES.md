# Releases and verified images

> **Status: verified (2026-12-06, with 0.2.0).** The workflow built, signed
> and published all nine images with attested SBOMs, and the installer's own
> verification refused the identity of another tag or repository. On a fresh
> CPU-only virtual machine, `install.sh --use-release 0.1.0` installed from
> the released images; `update.sh --use-release` moved it through
> 0.2.0-rc.1 to rc.3, back to 0.1.0 and forward again with the data intact;
> and a second, empty machine was rebuilt from the off-site backup alone
> (`docs/DISASTER_RECOVERY.md`). With 0.4.0 (2026-12-10) the same VM went
> from 0.3.0 to 0.4.0-rc.2 (new migrations), passed the gateway and coding-team
> tests and a point-in-time recovery check, was rolled back to 0.3.0 by
> restoring the pre-update snapshot, and was updated again, with the data intact
> at each step. Not verified on a virtual machine: the GPU profile, which the
> live server runs.

A Virelo release is a version tag `vMAJOR.MINOR.PATCH` on the repository.
For each one, the release workflow (`.github/workflows/release.yml`)
publishes:

| What | Where |
| --- | --- |
| Container images `virelo-backend`, `virelo-web`, `virelo-admin`, `virelo-browser`, `virelo-recovery`, `virelo-sandboxd`, `virelo-sandbox-dev`, `virelo-comfyui`, `virelo-speech` | `ghcr.io/<owner>/virelo-<name>:<version>` (for this repository `ghcr.io/alzywelzy/…`) |
| A cosign signature for each image | In the registry, next to the image (keyless: a Sigstore certificate issued to the release workflow, logged in the Rekor transparency log) |
| A CycloneDX SBOM for each image (made with syft) | Attached to the GitHub release, and attested to the image with cosign (`--type cyclonedx`) |
| The source tarball `virelo-<version>.tar.gz` | GitHub release |
| `SHA256SUMS` of the tarball and SBOMs, and `SHA256SUMS.sigstore.json`, its cosign signature bundle | GitHub release |
| Release notes | The `## [<version>]` section of `CHANGELOG.md`, plus the image digests |

Images are built for `linux/amd64`; the portable ones (backend, web, admin,
browser, recovery, sandboxd, sandbox-dev) also for `linux/arm64` when the maintainers enable it. ComfyUI and
speech are CUDA images, amd64 only. Nobody holds a signing key: the
signature proves the image was built by this repository's release workflow
for that tag.

## Installing a release

The release images replace the images `install.sh` would otherwise build.
The rest of the installation (compose file, scripts, configuration) still
comes from the source, so the checkout must be the same version.

```sh
git clone https://github.com/AlzyWelzy/virelo.git && cd virelo
git checkout v1.2.3
sudo ./install.sh --use-release 1.2.3 --public-url https://virelo.example.org --admin-email admin@example.org
```

Or from the source tarball, after [checking it](#checking-the-source-tarball):
unpack it and run the same `install.sh` line inside.

With `--use-release`, the installer:

1. writes `VIRELO_IMAGE_TAG=1.2.3` and `VIRELO_IMAGE_REGISTRY` (default
   `ghcr.io/alzywelzy`) into `/srv/virelo/config/virelo.env`. From then on
   the scripts add `compose.release.yaml` to `compose.yaml`, which points the
   Virelo services at the release images and sets `pull_policy: never`, so
   Docker Compose never fetches one by itself;
2. installs cosign (pinned version, checksum-verified) if needed;
3. for every release image the stack uses: resolves the tag to a digest,
   runs `cosign verify` on that digest, requiring a certificate for
   `https://github.com/AlzyWelzy/virelo/.github/workflows/release.yml@refs/tags/v1.2.3`
   from the issuer `https://token.actions.githubusercontent.com`, then pulls
   the image **by that digest** and tags it locally. Any failure stops the
   install before anything starts;
4. continues as usual: third-party images, models, start.

Updating to a newer release:

```sh
sudo ./update.sh --use-release 1.2.4
```

This backs up, checks out tag `v1.2.4` (a detached HEAD), verifies and pulls
its images, downloads new models, migrates and restarts. If it fails, it
prints how to go back to the previous release
([UPGRADE_GUIDE.md](UPGRADE_GUIDE.md#rolling-back)).

Settings:

| Variable (in `virelo.env`, or the environment for the repository) | Meaning |
| --- | --- |
| `VIRELO_IMAGE_TAG` | Release in use, without the `v`. Empty: build from source. |
| `VIRELO_IMAGE_REGISTRY` | Where the images are. Change it only for a mirror that keeps the same image names and signatures. |
| `VIRELO_RELEASE_REPO` | The repository whose release workflow must have signed the images (default `AlzyWelzy/virelo`). Set it in the environment when you run a fork's releases. |

## Building from source instead (fallback)

Building locally is always possible and is what installs without
`--use-release` do:

```sh
sudo ./install.sh --build-from-source     # clears VIRELO_IMAGE_TAG, builds the images from this checkout
```

Use it when the registry is unreachable, when you run modified code, or when
verification fails. The images are then built from exactly the code you have
checked out, which you can review.

### If verification fails

`install.sh`/`update.sh` stop with "signature verification FAILED". Do not
work around it. Possible causes: the image was replaced in the registry, the
tag is not an official release, the clock of the machine is far off, or the
Sigstore services were unreachable. Check the time (`timedatectl`), try
again, compare the digest with the one in the release notes, and if it still
fails, build from source and report it as described in
[SECURITY.md](../SECURITY.md).

## Checking by hand

Images, with cosign 3 (the major version the workflow signs with):

```sh
V=1.2.3
ID="https://github.com/AlzyWelzy/virelo/.github/workflows/release.yml@refs/tags/v$V"
ISSUER=https://token.actions.githubusercontent.com
cosign verify --certificate-identity "$ID" --certificate-oidc-issuer "$ISSUER" ghcr.io/alzywelzy/virelo-backend:$V
cosign verify-attestation --type cyclonedx --certificate-identity "$ID" --certificate-oidc-issuer "$ISSUER" \
  ghcr.io/alzywelzy/virelo-backend:$V >/dev/null && echo "SBOM attestation OK"
```

### Checking the source tarball

```sh
V=1.2.3
cosign verify-blob --bundle SHA256SUMS.sigstore.json \
  --certificate-identity "https://github.com/AlzyWelzy/virelo/.github/workflows/release.yml@refs/tags/v$V" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com SHA256SUMS
sha256sum --check --ignore-missing SHA256SUMS
```

## Image downloads that fail or hang

Some networks break large downloads from `ghcr.io` and CDNs with HTTP/2
stream errors, and `docker pull` then hangs. `install.sh` and `update.sh`
give each `docker pull` `VIRELO_PULL_TIMEOUT` seconds (default 1800). If it
fails or runs out of time, they download the image themselves: the manifest
and each layer over HTTP/1.1 with `curl -C -` (resumable, retried), every
file checked against its digest, assembled as an OCI image layout and
imported with `docker load`. Partial layers stay in `/srv/virelo/cache/oci/`
and are resumed on the next run; finished ones are deleted after the import.
This works for public images on Docker Hub, `ghcr.io` and other registries
with anonymous token access. Release images fetched this way are still
fetched by their verified digest, and the manifest is checked against it.

## For maintainers: making a release

1. Add a `## [1.2.3] - YYYY-MM-DD` section to `CHANGELOG.md` (move the
   entries from `Unreleased`). The workflow fails without it.
2. Commit, then tag and push: `git tag -s v1.2.3 -m "Virelo 1.2.3" && git push origin v1.2.3`
   (`-a` instead of `-s` without a git signing key: what installs verify is the cosign signature the
   workflow makes, not the tag).
3. The workflow builds and pushes the images, signs them, makes and attests
   the SBOMs, verifies each image with the same identity the installer
   uses, and creates the GitHub release (marked as a pre-release when the
   version has a suffix such as `-rc.1`).
4. The first time: make the `virelo-*` packages **public** in the
   repository's package settings, or installs cannot pull them anonymously.

Repository settings the workflow uses: the `GITHUB_TOKEN` (packages: write,
contents: write, id-token: write; no other secrets), and the optional
variable `VIRELO_RELEASE_ARM64=true` to add arm64 builds of the portable
images.

Every action in the workflow is pinned to a full commit SHA, with the tag in
a comment. To update one, resolve the new tag to its commit
(`git ls-remote --tags https://github.com/<action> 'refs/tags/<tag>*'`) and
replace both. The cosign version in the workflow (`COSIGN_VERSION`) and in
`infrastructure/install/images.sh` (`COSIGN_VERSION` and its SHA-256 sums)
should move together.
