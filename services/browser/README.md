<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Browser: Virelo's sandboxed headless browser

A small HTTP service that opens one web page in headless Chromium and returns its readable text,
links and, optionally, a screenshot. The backend's `browse` agent tool
(`backend/src/virelo/research/`) calls it. Unlike `fetch_url`, it runs the page's JavaScript, so it
can read pages that build their content in the browser.

The pages are untrusted and the URLs come from a language model that a page may have
prompt-injected. **The service's main job is to make sure a page cannot reach anything but the
public internet.**

## API

`POST /v1/browse`

```json
{"url": "https://example.org/", "wait_ms": 0, "screenshot": false, "max_chars": 20000}
```

| Field | Default | Limits |
| --- | --- | --- |
| `url` | (required) | absolute `http`/`https`, at most 4,096 characters, no `user:pass@` |
| `wait_ms` | 0 | 0 to 10,000; extra wait after the `load` event, for late scripts |
| `screenshot` | false | viewport (1280×800) PNG, base64, dropped if over 4 MB |
| `max_chars` | 20,000 | 200 to 100,000 |

Response `200`:

```json
{
  "final_url": "https://example.org/",
  "status": 200,
  "title": "Example Domain",
  "text": "# Example Domain\n\nThis domain is for use in ...",
  "truncated": false,
  "links": [{"text": "Learn more", "href": "https://iana.org/domains/example"}],
  "screenshot_png_base64": null,
  "blocked": [{"url": "http://127.0.0.1/x.png", "reason": "this address is private or internal and cannot be fetched"}]
}
```

- `text` is the page's main content as Markdown-ish text: headings, lists, tables, code blocks and
  image alt text. It comes from `<main>`, `[role=main]` or the largest `<article>` when one holds
  most of the text, and from `<body>` otherwise. Navigation, footers, asides, forms and **hidden
  elements** (`display:none`, `visibility:hidden`, `aria-hidden`, zero opacity or font size) are
  left out. Hidden text is a common way to smuggle instructions into a page.
- `links` lists up to 150 unique `http(s)` links on the page, resolved and without fragments.
- `blocked` lists up to 50 requests the page tried to make and the service refused.

Errors return `{"detail": "...", "blocked": [...]}` with one of these statuses:

| Status | Meaning |
| --- | --- |
| 400 | Not an acceptable URL: wrong scheme, no host, credentials, malformed. |
| 403 | The URL, or a redirect or navigation from it, points at a private or internal address. |
| 415 | The URL is a file download, not a page. |
| 422 | Invalid request body. |
| 502 | The page could not be loaded: DNS failure, connection or TLS error, response too large. |
| 503 | Busy: every slot is in use and the queue is full. Comes with `Retry-After: 5`. |
| 504 | The page did not finish within the deadline. |

`GET /health` returns `200 {"status": "ok", "chromium": "...", "active": n, "queued": n, ...}`
while Chromium is running, and `503` otherwise.

## How internal targets are kept out

Layers, from the inside out:

1. **Chromium makes no network connections.** A context-wide Playwright route handler receives
   every HTTP(S) request Chromium wants to make: navigations, each redirect hop, frames,
   subresources, `fetch`/XHR, beacons, form posts, requests from workers. The handler performs the
   request itself and hands Chromium the response (`route.fulfill`). Other schemes are aborted.
2. **Each request is checked and pinned at connection time** (`app/netguard.py`, the same
   approach as `fetch_url` in `backend/src/virelo/agents/tools.py`). A custom httpcore network
   backend resolves the host, refuses it unless every address is public, and then dials exactly
   the address it checked. A DNS-rebinding answer therefore cannot switch the connection to an
   internal address. TLS still verifies the original host name. "Public" means globally routable:
   loopback, RFC 1918, CGNAT (`100.64/10`), link-local (`169.254/16` with cloud metadata,
   `fe80::/10`), unique-local, multicast, reserved, documentation and unspecified addresses are
   refused. IPv4-mapped IPv6 is unwrapped, and 6to4, Teredo and NAT64 addresses must be public
   both outside and inside. Docker service names (`postgres`, `valkey`, ...) resolve to private
   `172.x` addresses and are refused like any other.
3. **Redirects are checked per hop, and never handed to Chromium.** Chromium follows a 3xx that a
   route handler fulfils *without* intercepting the next hop. Testing showed this: the hop went
   straight to Chromium's network stack, where layer 4 stopped it. So the handler follows
   subresource and frame redirects itself, at most 8 hops, each checked and pinned as in step 2.
   Cookies and `Authorization` are dropped when a hop changes origin. For a main-frame navigation it
   aborts instead and records the target. The engine then navigates to that target, which is
   intercepted like any other navigation, so `final_url` stays correct. If the main page is
   redirected or navigated (by script or `<meta refresh>`) to a refused address or a non-web scheme,
   the whole call fails with `403`.
4. **Chromium could not reach the network even if a request escaped interception.** It is
   launched with a proxy that leads nowhere (`--proxy-server=http://127.0.0.1:9` with
   `--proxy-bypass-list=<-loopback>`, so loopback is proxied too) and a host resolver that answers
   NOTFOUND for every name (`--host-resolver-rules=MAP * ~NOTFOUND`).
5. **WebSockets, WebRTC, service workers, downloads, popups.** WebSockets are refused
   (`route_web_socket`), and a WebSocket from a worker hits the dead proxy. WebRTC may use only
   proxied TCP (`--force-webrtc-ip-handling-policy=disable_non_proxied_udp`), of which there is
   none, and its constructors are removed from every frame before page scripts run. So no ICE
   candidates or local IPs leak. Service workers are blocked, downloads refused and popups closed.
   Background networking, DNS prefetch, hyperlink pings, component updates and crash reporting are
   switched off.
6. **No state survives a request.** Each request gets a fresh browser context: no cookies,
   storage, cache or permissions carry over. The context is closed afterwards.
7. **Bounded resources.** Per request:

   | Limit | Default | Variable |
   | --- | --- | --- |
   | Deadline | 20 s | `BROWSER_TIMEOUT_S` |
   | Bytes per response (decoded) | 5 MB | `BROWSER_MAX_RESPONSE_BYTES` |
   | Bytes per page, all requests | 25 MB | `BROWSER_MAX_PAGE_BYTES` |
   | Requests per page | 300 | `BROWSER_MAX_REQUESTS` |
   | Links returned | 150 | `BROWSER_MAX_LINKS` |

   Audio and video are not fetched, and only `gzip`/`deflate` encodings are accepted. Across
   requests: `BROWSER_MAX_CONCURRENCY` pages at once (default 2), up to `BROWSER_MAX_QUEUE` waiting
   (default 8, at most `BROWSER_QUEUE_TIMEOUT_S` = 30 s), beyond that `503`. Chromium is
   restarted after `BROWSER_RECYCLE_AFTER` pages (default 200) and whenever it has crashed.
8. **Text extraction runs in an isolated JavaScript world** (a CDP isolated world: same DOM, fresh
   built-ins), so page scripts cannot tamper with the extractor.
9. **The container**: see [Compose](#compose). Non-root (UID 10001), read-only root filesystem,
   all capabilities dropped, `no-new-privileges`, memory and PID limits, and in production its own
   `egress` network.

### What it does not protect against

- **Chromium's own sandbox is off** (`--no-sandbox`, Playwright's default in containers). It needs
  user namespaces, which Docker's default seccomp profile and Ubuntu's AppArmor policy deny to an
  unprivileged container. A renderer exploit would run as UID 10001 in a read-only, capability-less
  container. It could still reach the internet and the networks the container is attached to.
  Setting `BROWSER_CHROMIUM_SANDBOX=1` turns Chromium's sandbox on where the host allows it. On the
  development server (Ubuntu 26.04, Docker 29, `cap_drop: ALL`) it does not: Chromium exits with
  "sandboxing failed".
- **gVisor is not ready yet.** Under `runtime: runsc` (installed by Virelo's installer) the service
  and Chromium start and internal targets are refused. However, Docker's embedded DNS
  (`127.0.0.11`) does not answer inside gVisor on a user-defined network, so every public host
  fails with "cannot resolve". Making it work needs an explicit `dns:` resolver for the container,
  which has not been tested. gVisor would add a kernel boundary around Chromium.
- **Network placement.** The guard is enforced in the service. To have the network enforce it as
  well, give the container no route to internal services. In compose it needs `egress` for the
  internet and one network the backend can reach it on. If that network is the shared `backend`
  network, a compromised container could connect to Postgres and the others directly. A dedicated
  internal network shared only by the worker and the browser closes that.
- **Public-internet abuse.** The service will fetch any public URL a model asks for. That includes
  URLs carrying data from the conversation in query strings, which is the general exfiltration
  risk of any browsing agent.
- **The text is untrusted.** Hiding invisible text helps, but visible text can still carry
  instructions. The tool docstrings and agent instructions tell the model to treat it as data.

## Build, run, test

```sh
docker build -t virelo/browser:local services/browser
docker build --target test -t virelo/browser-test:local services/browser

# unit and end-to-end tests (real Chromium, local test servers)
docker run --rm virelo/browser-test:local
```

The tests start a "public" test site and an "internal" server on `127.0.0.1`. The site is reachable
as `public.test` only, through a resolver stub. The internal server counts every connection it
gets. They check that direct internal targets (`127.0.0.1`, `localhost`, `[::1]`,
`169.254.169.254`, CGNAT, link-local, IPv4-mapped and numeric forms), Docker service names, a
DNS-rebinding answer, public-to-internal redirects, script and `<meta refresh>` navigations, and a
page loading internal images, scripts, styles, frames, `fetch`, beacons, WebSockets (page and
worker) and EventSource are all refused, **and** that the internal server received no connection at
all. The Docker-name tests run only where those names resolve: attach the test container to a
network with containers aliased `postgres`, `valkey`, `searxng` and `api`.

Dependencies are pinned with hashes in `requirements.txt`, compiled from `requirements.in`:

```sh
uv pip compile --python-version 3.12 --generate-hashes requirements.in -o requirements.txt
uv pip compile --python-version 3.12 --generate-hashes requirements-test.in -c requirements.txt -o requirements-test.txt
```

The Chromium build is the one bundled with the pinned Playwright version, `playwright install
--only-shell chromium`, so only the headless shell is installed: no Firefox, WebKit or headed
Chromium.

## Compose

```yaml
  browser:
    build: { context: ./services/browser }
    image: virelo/browser:local
    restart: unless-stopped
    user: "10001:10001"
    read_only: true
    tmpfs: ["/tmp:size=512m,mode=1777"]
    shm_size: 256m
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    # runtime: runsc        # not yet: DNS fails under gVisor, see above
    environment:
      BROWSER_TIMEOUT_S: "20"
      BROWSER_MAX_CONCURRENCY: "2"
      BROWSER_MAX_QUEUE: "8"
    networks:
      backend: {}
      egress: { gw_priority: 1 }   # default route (internet) through egress
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=4).status==200 else 1)"]
      interval: 15s
      timeout: 5s
      retries: 4
      start_period: 20s
    logging: *logging
    mem_limit: 2g
    pids_limit: 512

networks:
  egress:
    name: virelo_egress
    driver_opts: { com.docker.network.bridge.enable_icc: "false" }
```

The worker reaches it as `http://browser:8000` (`VIRELO_BROWSER_URL`).

## Licences

| Component | Licence |
| --- | --- |
| This service | AGPL-3.0-or-later |
| Playwright (Python package and bundled Node.js driver) | Apache-2.0 |
| Chromium headless shell | BSD-3-Clause, plus the third-party licences Chromium bundles (listed in its `about:credits`) |
| Node.js (bundled in Playwright's driver) | MIT |
| FastAPI, Starlette, Pydantic, Uvicorn, HTTPX, HTTPCore, h11, AnyIO, idna | MIT / BSD-3-Clause (idna) |
| certifi | MPL-2.0 |
| greenlet | MIT and PSF-2.0 |
| opentelemetry-api (pulled in by FastAPI; API only, no SDK or exporter, sends nothing) | Apache-2.0 |
| Debian packages installed by `playwright install-deps` (fonts, X11/GTK libraries) | various free licences |
