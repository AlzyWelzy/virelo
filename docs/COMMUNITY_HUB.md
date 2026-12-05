<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Community Hub: sharing agents, automations, templates and knowledge

The Community Hub lets people share what they build in Virelo as **packages**: single `.vpkg` files that
hold custom agents, automations, Studio templates, video templates, brand kits, prompt libraries and
knowledge collection seeds. A package can be exported from one workspace and imported into another, on the
same installation or a different one.

There is **no central Virelo service**. Packages are plain files; a "hub" is any static `index.json` served
over https, so anyone can run one on GitHub Pages, Codeberg Pages, GitLab Pages or their own web server. No
accounts, no payments, no tracking: an installation only contacts the index addresses its administrator
added, and only to download the index and the packages someone chose to install.

This page has four parts: what is in a package and how imports are kept safe, using the Hub (web app),
running it (administrators and operators), and publishing a hub with a Git repository. The API is listed at
the end.

## Packages

A `.vpkg` file is a zip archive:

```
manifest.json            what the package is and contains (always first)
signature.json           optional ed25519 signature over the exact bytes of manifest.json
items/<kind>/<key>.json  one file per item
files/...                fonts, logos, intro/outro clips, knowledge documents
```

`manifest.json`:

| Field | Meaning |
| --- | --- |
| `format` | `virelo-package/1` |
| `name` | lower-case letters, digits and `-`, up to 64 characters. Updates keep the same name. |
| `version` | a [semantic version](https://semver.org) (`1.2.0`, `2.0.0-rc.1`). |
| `licence` | an SPDX identifier (or `A OR B` / `A AND B`) of an OSI- or FSF-approved licence, or a Creative Commons licence (`CC0-1.0`, `CC-BY-4.0`, …). Anything else is refused. `NC`/`ND` variants are accepted with a warning that they are not free-culture licences. `license` is accepted as a spelling. |
| `author`, `description`, `homepage` (https only), `keywords` | shown before import |
| `kinds` | the kinds of item inside; must match `contents` |
| `min_virelo_version` | oldest Virelo release the package works with; older installations refuse it |
| `contents` | `{kind, key, name, path}` for every item; `path` is `items/<kind folder>/<key>.json` |
| `files` | `{path, sha256, size}` for **every** other file in the archive |
| `permissions` | what the exporter computed the package needs (tools, high-risk tools, network hosts, secret names). Informational only: the importer recomputes it and never trusts it. |

Item kinds:

| Kind | Contains | Not included |
| --- | --- | --- |
| `agent` | name, slug, instructions, model, tools, approval tools, limits, which knowledge it uses (`all`, `none` or seed keys in the same package) | conversation history, memories |
| `automation` | the workflow graph, its trigger, and the **names** of the secrets it uses, with the hosts each secret may be sent to | secret values, run history. Literal credentials in request headers are replaced with `{{ secrets.NAME }}` references, credential-like settings are emptied, email recipients become "me" and passwords in URLs are removed. |
| `studio_template` | a generator (image, video or speech) and its settings | |
| `video_template` | a timeline with every file replaced by a named placeholder, text variables, a platform preset | the clips themselves |
| `brand_kit` | colours, caption and text styles, fonts (`.ttf`/`.otf`), light and dark logos, intro and outro clips | files larger than 20 MB, listed as `missing_files` so the importer knows what to add |
| `prompt_library` | titled prompts with tags | |
| `knowledge` | a collection with its documents (files up to 20 MB each, in the formats the knowledge base reads) and web page addresses | the index; documents are re-indexed after import |

### Reading a package safely

Every package is treated as hostile until checked. Before anything is shown:

- **Size limits**: 50 MiB per package (`VIRELO_HUB_MAX_PACKAGE_BYTES`), 200 MiB unpacked, 50 MiB per file,
  2 MiB per JSON file, 1000 entries.
- **Zip bombs**: sizes are counted while decompressing, not taken from the zip headers; files over 1 MiB that
  compress better than 200:1 are refused.
- **Zip slip**: absolute paths, `..`, `.`, empty segments, backslashes, drive letters, unusual characters,
  duplicate names (also differing only in case), symbolic links, encrypted entries and unusual compression
  methods are refused. Nothing is ever extracted to disk; files are read into memory and stored by Virelo
  under names it chooses.
- **Completeness**: every file must be listed in the manifest with a matching sha256 and size, and every
  listed file must exist, so a signature over the manifest covers the whole package.
- **Schema**: the manifest and every item are validated against strict schemas (unknown fields are
  refused); problems are listed by path.

### Signatures and trust

Each installation has one **publisher key**: an ed25519 key pair created the first time someone exports a
signed package (or by an administrator on the admin Hub page). The private key is stored encrypted with the
installation's secret key and never leaves the server, is never logged and is never returned by the API.
The package's signature covers the exact bytes of `manifest.json`, which lists the sha256 of every other
file.

A key is identified by its **fingerprint**, the sha256 of the raw public key, shown as
`df7d:337b:35d9:1049:…`. Publish your fingerprint wherever people download your packages so they can check it.

On import Virelo verifies the signature and shows the signer and fingerprint:

- **Invalid signature** (the package was changed after signing): always refused.
- **Unsigned**: allowed unless the policy requires signatures; the importer must tick "I understand this
  package is not verified".
- **Unknown key** (trust on first use): allowed, with the same acknowledgement; the key is then
  remembered as *seen*.
- **Different key than last time** for a package that is already installed: the importer must explicitly
  accept the new key (the publisher may have rotated it, or someone else is publishing under that name).
- **Blocked key**: refused.
- **This installation's key, or a key an administrator marked trusted**: shown as *verified*; no
  acknowledgement needed.

### What happens on import

1. The package is uploaded (or downloaded from an index, see below), checked as above, and analysed
   against the workspace: each item is **new**, **unchanged**, a **conflict** (same slug or name exists;
   shown with a field-by-field diff) or **invalid** (with the reasons).
2. The importer chooses per item: **create**, **rename** (import as a copy with a free slug/name),
   **replace** (overwrite; agents get a new version so the old one stays in the history) or **skip**.
   The default is rename for conflicts, replace for items this package installed before, skip for
   unchanged items.
3. Security review, enforced by the server whatever the browser sends:
   - **Agents never get high-risk tools without explicit confirmation.** Tools that change things outside
     Virelo (web requests, code changes, commands, commits — anything the tool registry marks high risk),
     media generation tools (they use GPU quota) and tools this installation does not know are removed
     unless the importer ticks each one. Confirmed high-risk tools always require approval before each
     use. Imported agents are not delegable until someone turns that on.
   - **Automations always arrive disabled**, with no secrets. The result lists the secret names to fill
     in (Automations → the automation → Secrets) and the hosts each may be sent to. Schedules start only
     when someone enables the automation.
   - Brand kit fonts are checked to be real TrueType/OpenType files and logos real images before they are
     stored as workspace files.
   - Knowledge documents are stored as workspace files and indexed by the usual ingestion jobs.
4. The package is recorded as **installed** (name, version, signer, what it created or replaced) so that
   updates can be offered, and the import is written to the audit log (`hub.import`).

Uninstalling a package forgets it; with "also delete what it created", items it created are removed too
(items it replaced are kept, they existed before).

## Using the Hub (web app)

Open **Hub** in the workspace sidebar (`/w/<workspace>/hub`). Members, admins and owners can import and
export; viewers can look but not change anything.

- **Installed**: packages in this workspace, their signer, and an **Update** button when an index has a
  newer version. An update is an ordinary import with a preview, so changed tools or new secrets are
  reviewed again.
- **Browse**: packages from the installation's indexes, with search and a filter by kind. Install picks
  the newest stable version; other versions can be chosen.
- **Import**: upload a `.vpkg`, review the preview (signature, licence, policy, every item, permissions,
  network hosts, secrets) and apply. Previews can be discarded.
- **Export**: pick items, give the package a name, version, licence and author, and build it. The signed
  `.vpkg` is saved in Files (with provenance) and offered for download, with its fingerprint and a list of
  anything that was left out or changed (for example credentials removed from an automation).
- **Library**: Studio templates and prompt libraries, the two kinds that exist only for sharing.

## Running it (administrators and operators)

The admin console has a **Community Hub** page (`/hub`):

- **Import policy** (applies to all workspaces): allow imports at all; allow installs from indexes;
  require a valid signature; only trusted publishers; allow high-risk tools in imported agents (off removes
  them always, on still requires per-tool confirmation); blocked package names (shell patterns such as
  `crypto-*`). Every change is audited.
- **Publisher key**: create, rename or rotate. Rotating creates a new key for future exports; the old key
  stays trusted here. People who installed your packages will be asked to accept the new key on their next
  update.
- **Package indexes**: add (https only), enable or disable, refresh now, remove. Status and the last error
  are shown per index.
- **Publishers**: every key the installation has seen. Mark keys you checked as *trusted*, block keys, add
  a key by its base64 public key before ever importing from it, or forget a key.

Settings (environment variables, all optional):

| Variable | Default | Meaning |
| --- | --- | --- |
| `VIRELO_HUB_DEFAULT_INDEX_URL` | empty | An index added automatically (enabled) on first start. Empty: no index; Virelo contacts nobody until an administrator adds one. |
| `VIRELO_HUB_PUBLISHER_NAME` | `Virelo at <host>` | Publisher name for the key created automatically on first export. |
| `VIRELO_HUB_MAX_PACKAGE_BYTES` | 52428800 (50 MiB) | Largest package accepted for upload, download or export. |
| `VIRELO_HUB_MAX_INDEX_BYTES` | 5242880 (5 MiB) | Largest index.json read. |
| `VIRELO_HUB_REFRESH_HOURS` | 6 | How often enabled indexes are re-fetched (Temporal schedule `hub-refresh-sources`). 0 pauses the schedule; indexes are then fetched only when added or refreshed by hand. |

**Network safety.** Indexes and packages are fetched only over https, through the same SSRF-safe
transport the agents' web tools use: every connection is pinned to an address that was checked to be
public, so an index cannot make Virelo reach internal services, cloud metadata addresses or the local
network — also not through redirects (at most three, each checked) or DNS rebinding. There is no bypass,
so an index on a private network cannot be used; host it on a public https address. Requests carry no
cookies, no credentials and the user agent `Virelo-Hub/1 (self-hosted)`; conditional requests
(`ETag`/`Last-Modified`) keep refreshes cheap. A failing index keeps its last good copy. A package's
sha256 must match the index before the package is even opened.

**Jobs.** Exports (`hub.export`), index downloads (`hub.fetch`) and imports (`hub.import`) run as jobs on
the `cpu-default` queue and cannot be started through the generic jobs API. Uploaded and downloaded
packages are stored temporarily under `hub/<workspace>/<import>.vpkg` in object storage and deleted when
the import is applied or discarded.

**Audit log**: `hub.export`, `hub.import`, `hub.uninstall`, `hub.policy`, `hub.publisher_key_*`,
`hub.source_*`, `hub.publisher_*`. Webhooks and the event stream get `hub.package.installed`.

**Backups**: the Hub tables (`hub_sources`, `hub_publishers`, `hub_installed_packages`, `hub_imports`,
`hub_library_items`) are in the main database and the encrypted publisher key in `system_settings`, so the
normal backup covers them. Restoring onto a new server keeps the publisher key only if the installation's
secret key is restored too.

## Publishing a hub with a Git repository

1. **Create the packages.** In Virelo, Hub → Export. Use a stable package name, raise the version for
   every release, pick a licence, keep "Sign" ticked, and download the `.vpkg`. Note your fingerprint
   (admin console → Community Hub → Publisher key).
2. **Create a repository**, for example `my-virelo-hub`, with this layout:

   ```
   README.md          what the hub offers and your publisher fingerprint
   packages/
     support-pack-1.0.0.vpkg
     support-pack-1.1.0.vpkg
   index.json         generated
   ```

3. **Generate the index** with the script from the Virelo repository (Python 3.9+, standard library only;
   install `cryptography` to have signatures verified as well):

   ```sh
   pip install cryptography   # optional but recommended
   python3 path/to/virelo/scripts/hub/build_index.py . --name "My hub" \
       --description "Support agents and prompt libraries" --require-signed \
       --signer <first 16+ hex characters of your fingerprint>
   ```

   It opens every `*.vpkg` with the same checks Virelo uses, skips (and names) anything broken, unsigned or
   signed by another key, and writes `index.json` with relative URLs, sha256, size and signer of every
   version. Run inside a Virelo checkout with the backend installed (`cd backend && uv run python
   ../scripts/hub/build_index.py ...`) it also uses Virelo's own package reader. `--strict` makes it exit
   with status 1 when something was skipped, which is useful in CI. Re-running keeps each version's
   `published_at`.

4. **Serve it over https.** On GitHub: Settings → Pages → deploy from the default branch, root folder. The
   index is then at `https://<user>.github.io/my-virelo-hub/index.json`. Any static host works the same way
   (Codeberg Pages, GitLab Pages, a plain web server); the index can also point to packages elsewhere, for
   example release assets, with absolute https URLs.
5. **Share the index address and your fingerprint.** People add the address on their admin Hub page and,
   ideally, add your public key as *trusted* after checking the fingerprint against your README.

**Example index.** The project publishes a small test index from the `gh-pages` branch of its repository:
`https://alzywelzy.github.io/virelo/hub/index.json`, with one CC0 package, `virelo-examples` (an agent with no
tools and a prompt library), signed by the key with fingerprint
`73e9:3e56:5609:08a3:34c8:532f:8c6e:b771:039e:57fb:ad33:bf75:84d4:68f0:7bc6:031b`. Add it to try the Browse
and install flow; `VIRELO_E2E_EXTERNAL=1 infrastructure/tests/e2e.sh tests/e2e/test_hub_public_index.py`
does the whole round trip (add the index, install, uninstall, remove the index) automatically.

To automate step 3, a GitHub Actions workflow can run the script on every push that changes `packages/`
and commit `index.json`, or publish the folder with the Pages action.

The index format (`virelo-hub-index/1`):

```json
{
  "format": "virelo-hub-index/1",
  "name": "My hub",
  "description": "…",
  "generated_at": "2026-12-04T12:00:00+00:00",
  "packages": [
    {
      "name": "support-pack", "description": "…", "author": "…", "licence": "Apache-2.0",
      "kinds": ["agent", "prompt_library"], "keywords": ["support"], "homepage": "https://…",
      "versions": [
        {"version": "1.1.0", "url": "packages/support-pack-1.1.0.vpkg", "sha256": "…", "size": 12345,
         "min_virelo_version": "0.1.0", "signer": "<fingerprint>", "published_at": "…"}
      ]
    }
  ]
}
```

Virelo lists at most 2000 packages and 50 versions per package from one index, skips (with a warning)
entries that are invalid, use a non-https URL or a licence it does not accept, and treats the newest
version without a pre-release tag as "latest". The index's `signer` is a hint only; the signature inside
the package is what is verified.

## API

All under `/api`, session or API-token authentication; workspace routes need membership (viewers read
only).

| Method and path | Purpose |
| --- | --- |
| `GET /hub/format` | package format, kinds, accepted licences, size limit |
| `GET /workspaces/{ws}/hub/installed` | installed packages, with update information |
| `DELETE /hub/installed/{id}?remove_items=true` | uninstall (optionally delete created items) |
| `GET /hub/sources` | enabled indexes (read-only view) |
| `GET /workspaces/{ws}/hub/browse?q=&kind=&source_id=` | search the cached indexes |
| `GET /workspaces/{ws}/hub/exportable` | items that can go into a package |
| `POST /workspaces/{ws}/hub/exports` | start an export job (`{name, version, licence, author, description, homepage, keywords, sign, items: {agents, automations, video_templates, brand_kits, library_items, knowledge, include_documents}}`) |
| `GET /workspaces/{ws}/hub/exports` | recent export jobs |
| `POST /workspaces/{ws}/hub/imports` | upload a `.vpkg` (multipart field `file`); returns the preview. Invalid packages: 422 with `{code: "invalid_package", message, problems}` |
| `POST /workspaces/{ws}/hub/imports/from-index` | `{source_id, name, version?}`: download and preview |
| `GET /workspaces/{ws}/hub/imports`, `GET /hub/imports/{id}` | previews and their state |
| `POST /hub/imports/{id}/apply` | `{items: {ref: {action, confirm_tools}}, accept_signer_change, acknowledge_unverified}`; 202 and a job; 409 when an acknowledgement is missing |
| `DELETE /hub/imports/{id}` | discard a preview |
| `GET/POST /workspaces/{ws}/hub/library`, `PATCH/DELETE /hub/library/{id}` | Studio templates and prompt libraries |

Administrators (`/api/admin/hub`, superadmin only): `GET ` (overview), `PUT /policy`,
`POST /publisher-key` (`{action: create|rotate|rename, name}`), `GET/POST /sources`,
`PATCH/DELETE /sources/{id}`, `POST /sources/{id}/refresh`, `GET/POST /publishers`,
`PATCH/DELETE /publishers/{fingerprint}`.
