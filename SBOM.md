# Software bill of materials (SBOM)

An SBOM lists every component, with version and licence, that ends up in a
build. Virelo uses the [CycloneDX](https://cyclonedx.org/) format.

**Status:** the CI workflow (`.github/workflows/ci.yml`) has an `sbom` job
that builds a CycloneDX SBOM of the source tree (Python and npm
dependencies, via Syft) on every push to `main` and keeps it as a workflow
artifact named `virelo-source-sbom.cdx.json`. The release workflow
(`.github/workflows/release.yml`) makes a CycloneDX SBOM of every published
container image with Syft, attaches it to the GitHub release and attests it
to the image with cosign ([docs/RELEASES.md](docs/RELEASES.md)). No release
has been made yet, so for now generate SBOMs yourself with the commands
below.

## Container images (recommended)

[Syft](https://github.com/anchore/syft) (Apache-2.0) reads an image and
reports both the operating-system packages and the language packages inside
it. Build the images first (`sudo ./install.sh`, or
`./infrastructure/install/stack.sh build`), then:

```sh
mkdir -p sbom
for img in virelo/backend:local virelo/web:local virelo/admin:local; do
  syft "$img" -o cyclonedx-json="sbom/$(echo "$img" | tr '/:' '__').cdx.json"
done
```

The same works for the third-party images in `compose.yaml`, for example:

```sh
syft traefik:v3.8.0 -o cyclonedx-json=sbom/traefik.cdx.json
syft grafana/grafana:13.0.14 -o cyclonedx-json=sbom/grafana.cdx.json
```

## Python backend

With [cyclonedx-py](https://github.com/CycloneDX/cyclonedx-python)
(Apache-2.0), from an environment where the backend is installed:

```sh
(cd backend && uv sync --no-dev && uv pip install cyclonedx-bom \
  && uv run --no-sync cyclonedx-py environment -o ../sbom/backend-python.cdx.json)
```

`--no-sync` stops `uv run` from adding the development dependencies back.
The SBOM will also list `cyclonedx-bom` itself; that is harmless.

`cyclonedx-py environment` describes what is actually installed, including
transitive dependencies. `uv sync` installs the versions pinned in
`backend/uv.lock`, so the result is reproducible.

## Web and admin front-ends

With [@cyclonedx/cyclonedx-npm](https://github.com/CycloneDX/cyclonedx-node-npm)
(Apache-2.0), which reads `package-lock.json`:

```sh
for app in web admin; do
  (cd "apps/$app" && npx --yes @cyclonedx/cyclonedx-npm --omit dev --output-file "../../sbom/$app.cdx.json")
done
```

Drop `--omit dev` to include build tools such as Tailwind and TypeScript.

## Checking an SBOM

- Licences: `jq -r '.components[] | [.name, .version, (.licenses // [] | map(.license.id // .license.name // .expression) | join(" "))] | @tsv' sbom/web.cdx.json`
- Known vulnerabilities: [Grype](https://github.com/anchore/grype)
  (Apache-2.0) reads CycloneDX: `grype sbom:sbom/web.cdx.json`. This
  downloads Grype's vulnerability database.

## Related files

- [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md): container images
- [DEPENDENCY_LICENSES.md](DEPENDENCY_LICENSES.md): direct Python and npm dependencies
- [MODEL_LICENSES.md](MODEL_LICENSES.md): model weights (not covered by SBOMs)
