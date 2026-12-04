<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# SearXNG: Virelo's self-hosted web search

[SearXNG](https://github.com/searxng/searxng) is a free metasearch engine: it sends a query to several
search engines and merges their results. Virelo runs its own instance so that agents can search the
web without an API key, a paid service or a third party that profiles the queries.

The backend's `web_search` tool (`backend/src/virelo/research/`) is the only client. It calls the
JSON API at `http://searxng:8080/search?format=json` on the internal `backend` network. The
instance has no route through Traefik and publishes no port, so its web UI is never exposed.

## Files

| File | Purpose |
| --- | --- |
| `settings.yml` | Instance settings, layered on SearXNG's defaults (`use_default_settings`). Mounted read-only at `/etc/searxng/settings.yml`. |
| `entrypoint.sh` | Wraps the image's entrypoint: takes the secret key from `SEARXNG_SECRET`, or generates a random one at each start. |

## Image

`searxng/searxng:2026.12.3-44427d4a8`: the official image, pinned to a dated tag. SearXNG
publishes a new dated tag for each upstream commit. To update, pick a newer tag from
[Docker Hub](https://hub.docker.com/r/searxng/searxng/tags), then run the checks under
[Testing](#testing) again. Engines break and get fixed upstream often, so check the engine list too.

## Settings, and why

| Setting | Value | Reason |
| --- | --- | --- |
| `search.formats` | `json`, `html` | `json` is the API the backend uses. `html` is kept only for manual inspection with `docker exec`; nothing exposes it. |
| `search.safe_search` | `1` (moderate) | Moderate filtering by default. The client also sends `safesearch=1`. |
| `server.limiter` | `false` | The limiter and bot detection protect public instances. Here the one client is Virelo's backend: a single internal IP with bursty agent traffic, which the limiter would wrongly treat as a bot. Per-user limits on tool calls are enforced in the backend. With the limiter off, no Valkey is needed (`valkey.url: false`). |
| `server.public_instance` | `false` | Not a public instance. |
| `server.image_proxy` | `false` | The instance never fetches result images. |
| `server.secret_key` | from the environment | See below. |
| `general.enable_metrics` | `false` | Engine statistics are not kept. They would never leave the container anyway. |
| `general.contact_url` | project URL | Wikimedia's User-Agent policy requires a contact; the `wikipedia` and `wikidata` engines refuse to load without one. It is sent only in the User-Agent of requests to Wikimedia. Override it with `SEARXNG_CONTACT_URL`. |
| `search.autocomplete`, `favicon_resolver` | empty | No calls to third-party autocomplete or favicon services. |
| `outgoing.request_timeout` / `max_request_timeout` | 4 s / 10 s | Bounds how long one search can take. |
| `plugins` | only `tracker_url_remover` | Removes tracking parameters from result URLs. The others serve the HTML UI. |

### Secret key

SearXNG reads `server.secret_key` from `SEARXNG_SECRET` in preference to the file. `entrypoint.sh`
uses that variable when it is set (at least 32 characters), and otherwise generates a random
48-character key at each start. The key signs preference cookies and image-proxy URLs; Virelo uses
neither, so a key that changes on restart breaks nothing. The settings file therefore contains no
secret and can stay in git.

### Engines

Only these engines are loaded (`use_default_settings.engines.keep_only`). None needs an API key or
an account:

| Category | Engines |
| --- | --- |
| general | Brave, Bing, Yandex, DuckDuckGo, Wikipedia, Wikidata |
| news | Bing News, Brave News, DuckDuckGo News, Wikinews |
| science | arXiv, PubMed, Semantic Scholar |
| it | GitHub, Stack Overflow, Ask Ubuntu, Super User, PyPI, MDN, Docker Hub, Arch Linux Wiki |

The backend searches the `general` category. Brave, Bing and Yandex are disabled in SearXNG's
defaults; `settings.yml` enables them.

Search engines often block datacenter IP addresses. When the settings were written, from the
development server:

- worked: Brave, Bing, Yandex, Bing News, Brave News, arXiv, Semantic Scholar, PubMed (sometimes
  slow), GitHub, Stack Exchange, MDN, Docker Hub;
- answered with a CAPTCHA or "access denied": DuckDuckGo, DuckDuckGo News, Qwant, Google.

When an engine fails, SearXNG suspends it for a while and returns the other engines' results. The
JSON response lists the failures in `unresponsive_engines`. DuckDuckGo stays enabled because it often
works from residential and small-provider IPs. Left out on purpose:

- **Google**: blocks datacenter IPs almost always.
- **Startpage, Mojeek**: upstream marks them `inactive` because they serve proof-of-work CAPTCHAs.
- **Qwant**: disabled upstream.
- **Crossref, OpenAIRE**: slow enough to push science queries to the 10-second cap.

Known upstream issue in this release: Brave sometimes returns its own relative redirect links
(`/go/v1/...`), which SearXNG reports as `http:///go/v1/...`. The backend client drops every result
whose URL has no host.

## Container hardening

The image's entrypoint runs as root unless told otherwise. Run the container as SearXNG's own user
(`977:977`), with a read-only root filesystem, tmpfs for `/etc/searxng` and `/var/cache/searxng`,
all capabilities dropped and `no-new-privileges`. It needs outbound internet access to reach the
search engines; the `backend` network provides that.

```yaml
  searxng:
    image: searxng/searxng:2026.12.3-44427d4a8
    restart: unless-stopped
    user: "977:977"
    entrypoint: ["/bin/sh", "/virelo-entrypoint.sh"]
    environment:
      SEARXNG_SECRET: ${SEARXNG_SECRET:-}   # empty: a random key is generated at each start
    volumes:
      - ./services/searxng/settings.yml:/etc/searxng/settings.yml:ro
      - ./services/searxng/entrypoint.sh:/virelo-entrypoint.sh:ro
    read_only: true
    tmpfs:
      - /etc/searxng:size=1m,uid=977,gid=977
      - /var/cache/searxng:size=64m,uid=977,gid=977
      - /tmp:size=16m
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    networks: [backend]
    healthcheck:
      test: ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/healthz"]
      interval: 15s
      timeout: 5s
      retries: 5
      start_period: 15s
    logging: *logging
    mem_limit: 512m
    pids_limit: 256
```

Set `SEARXNG_CONTACT_URL` in `environment` only when you have a value: an empty variable overrides
`contact_url` with an empty string, and the Wikipedia and Wikidata engines then stop loading.

## Testing

Start the instance on a scratch network, then query it from the host:

```sh
docker network create vdev-research-net
docker run -d --name vdev-research-searxng --network vdev-research-net \
  --read-only --tmpfs /var/cache/searxng:uid=977,gid=977 --tmpfs /etc/searxng:uid=977,gid=977 --tmpfs /tmp \
  -v "$PWD/services/searxng/settings.yml:/etc/searxng/settings.yml:ro" \
  -v "$PWD/services/searxng/entrypoint.sh:/virelo-entrypoint.sh:ro" \
  --entrypoint /virelo-entrypoint.sh --user 977:977 --cap-drop ALL --security-opt no-new-privileges:true \
  -p 127.0.0.1:28080:8080 searxng/searxng:2026.12.3-44427d4a8

curl -s 'http://127.0.0.1:28080/search?q=alan+turing&format=json' | python3 -m json.tool | head -40
curl -s 'http://127.0.0.1:28080/config' | python3 -c 'import json,sys; print([e["name"] for e in json.load(sys.stdin)["engines"] if e["enabled"]])'
```

`/healthz` returns `OK` when the instance is up; the compose healthcheck uses it.

## Licence

SearXNG is licensed under the GNU AGPL-3.0-or-later, the same licence as Virelo. Virelo uses the
unmodified official image and only adds configuration.
