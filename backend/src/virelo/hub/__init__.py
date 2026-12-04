# SPDX-License-Identifier: AGPL-3.0-or-later
"""Community Hub: shareable, signed packages of agents, automations, Studio templates, prompt libraries and
knowledge seeds, and self-hostable package indexes (docs/COMMUNITY_HUB.md).

- `manifest`: the package format (manifest and item schemas, semver, licences).
- `archive`: reading untrusted .vpkg archives safely (zip-slip, zip bombs, limits) and writing them.
- `signing`: ed25519 signatures and the installation's publisher key.
- `content`: exporting workspace items and analysing / applying an import (preview, conflicts, review).
- `index`: Hub indexes (static index.json files) and SSRF-safe fetching.
- `policy`: the installation's import policy (admin console).
- `workflows`: refreshing index caches (Temporal).

There is no central Virelo service: an index is any HTTPS URL serving a static index.json.
"""
