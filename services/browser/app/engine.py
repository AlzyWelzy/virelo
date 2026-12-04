# SPDX-License-Identifier: AGPL-3.0-or-later
"""Headless Chromium driven by Playwright, with every network request performed by the network guard.

Layers, from the inside out:

1. **Request interception.** A context-wide route handler receives every HTTP(S) request Chromium wants to
   make: top-level navigations, iframes, subresources, XHR/fetch, beacons, form posts. The handler performs
   the request itself through `netguard.public_client` (address checked and pinned at connect time) and hands
   Chromium the response with `route.fulfill`. Other schemes are aborted.
2. **Redirects are never handed to Chromium.** Chromium follows a fulfilled 3xx without intercepting the next
   hop, so the handler follows subresource redirects itself (checking each hop) and, for the main frame,
   aborts and lets `Engine._navigate` navigate to the target, which is then intercepted like any navigation.
3. **Chromium cannot reach the network on its own.** It is launched with a proxy that leads nowhere
   (127.0.0.1:9, with loopback included in proxying) and a host resolver that answers NOTFOUND for every
   name. Anything that ever escaped interception (a WebSocket from a worker, a prefetch, WebRTC) fails.
4. **WebSockets** are refused by `route_web_socket`; **WebRTC** is restricted to proxied TCP (none
   available) and its constructors are removed from every frame; **service workers** are blocked;
   **downloads** are refused; **popups** are closed.
5. **One fresh context per request** (no cookies, storage or cache survive), a hard deadline, byte budgets per
   response and per page, a request count cap, and bounded output.
6. **The container**: non-root, read-only root, no capabilities, its own egress network. See README.md.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from playwright.async_api import Browser, BrowserContext, Page, Playwright, Request, Route, async_playwright
from playwright.async_api import Error as PlaywrightError

from app import netguard

log = logging.getLogger("browser")

EXTRACT_JS = (Path(__file__).parent / "extract.js").read_text()

# Remove the WebRTC constructors in every frame before page scripts run.
DISABLE_WEBRTC_JS = """
(() => {
  for (const k of ["RTCPeerConnection", "webkitRTCPeerConnection", "RTCDataChannel", "RTCIceCandidate",
                   "RTCSessionDescription", "RTCRtpSender", "RTCRtpReceiver", "RTCRtpTransceiver"]) {
    try { Object.defineProperty(globalThis, k, { value: undefined, writable: false, configurable: false }); }
    catch (e) {}
  }
})();
"""

CHROMIUM_ARGS = [
    # Dead-end proxy: any request that is not intercepted and fulfilled by us goes here and fails. Chromium
    # bypasses proxies for loopback by default; "<-loopback>" removes that exception.
    "--proxy-server=http://127.0.0.1:9",
    "--proxy-bypass-list=<-loopback>",
    # Chromium's own resolver answers NOTFOUND for every host name.
    "--host-resolver-rules=MAP * ~NOTFOUND",
    # WebRTC: no UDP that is not proxied (and there is no working proxy), so no ICE candidates leak IPs.
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--dns-prefetch-disable",
    "--no-pings",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-domain-reliability",
    "--disable-sync",
    "--disable-breakpad",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--mute-audio",
    "--block-new-web-contents",
    "--disable-features=InterestFeedContentSuggestions,MediaRouter,OptimizationHints,Translate,"
    "AutofillServerCommunication,CertificateTransparencyComponentUpdater",
]

MAX_REDIRECTS = 8
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)
# Sent only to the origin they were meant for; dropped when a redirect crosses to another origin.
_ORIGIN_BOUND = {"cookie", "authorization"}
_REQ_DROP = {
    "host",
    "connection",
    "keep-alive",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "accept-encoding",
}
_RESP_DROP = {
    "content-encoding",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "alt-svc",
    "proxy-authenticate",
    "trailer",
    "upgrade",
}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Limits:
    timeout_s: float = float(_env_int("BROWSER_TIMEOUT_S", 20))
    max_concurrency: int = _env_int("BROWSER_MAX_CONCURRENCY", 2)
    max_queue: int = _env_int("BROWSER_MAX_QUEUE", 8)
    queue_timeout_s: float = float(_env_int("BROWSER_QUEUE_TIMEOUT_S", 30))
    max_response_bytes: int = _env_int("BROWSER_MAX_RESPONSE_BYTES", 5_000_000)
    max_page_bytes: int = _env_int("BROWSER_MAX_PAGE_BYTES", 25_000_000)
    max_requests: int = _env_int("BROWSER_MAX_REQUESTS", 300)
    max_links: int = _env_int("BROWSER_MAX_LINKS", 150)
    max_screenshot_bytes: int = _env_int("BROWSER_MAX_SCREENSHOT_BYTES", 4_000_000)
    recycle_after: int = _env_int("BROWSER_RECYCLE_AFTER", 200)
    chromium_sandbox: bool = os.environ.get("BROWSER_CHROMIUM_SANDBOX", "0") == "1"


class BrowseError(Exception):
    def __init__(self, status: int, detail: str, blocked: list[dict] | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.blocked = blocked or []


@dataclass
class _PageState:
    deadline: float
    limits: Limits
    client: httpx.AsyncClient
    bytes_total: int = 0
    requests: int = 0
    blocked: list[dict] = field(default_factory=list)
    main_nav_blocked: str | None = None
    redirect_to: str | None = None

    def remaining(self) -> float:
        return max(0.1, self.deadline - time.monotonic())

    def block(self, url: str, reason: str) -> None:
        if len(self.blocked) < 50:
            self.blocked.append({"url": url[:500], "reason": reason})


def _is_main_frame_nav(request: Request, page: Page | None) -> bool:
    try:
        return request.is_navigation_request() and page is not None and request.frame == page.main_frame
    except PlaywrightError:
        return False


class Engine:
    def __init__(self, limits: Limits | None = None) -> None:
        self.limits = limits or Limits()
        self._pw: Playwright | None = None
        self._browser: Browser | None = None
        self._launch_lock = asyncio.Lock()
        self._slots = asyncio.Semaphore(self.limits.max_concurrency)
        self._waiting = 0
        self._active = 0
        self._served = 0
        self._user_agent = ""

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        self._pw = await async_playwright().start()
        await self._ensure_browser()

    async def stop(self) -> None:
        if self._browser is not None:
            with contextlib.suppress(Exception):
                await self._browser.close()
        if self._pw is not None:
            with contextlib.suppress(Exception):
                await self._pw.stop()

    async def _ensure_browser(self) -> Browser:
        async with self._launch_lock:
            # Called from inside a slot: _active counts the caller, so <= 1 means no other page is open.
            recycle = self._served >= self.limits.recycle_after and self._active <= 1
            if self._browser is not None and self._browser.is_connected() and not recycle:
                return self._browser
            if self._browser is not None:
                with contextlib.suppress(Exception):
                    await self._browser.close()
            assert self._pw is not None
            self._browser = await self._pw.chromium.launch(
                headless=True,
                args=CHROMIUM_ARGS,
                chromium_sandbox=self.limits.chromium_sandbox,
                handle_sigint=False,
                handle_sigterm=False,
                handle_sighup=False,
            )
            self._served = 0
            major = self._browser.version.split(".")[0]
            self._user_agent = (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
                f"Chrome/{major}.0.0.0 Safari/537.36"
            )
            log.info("chromium %s started", self._browser.version)
            return self._browser

    def health(self) -> dict:
        ok = self._browser is not None and self._browser.is_connected()
        return {
            "status": "ok" if ok else "down",
            "chromium": self._browser.version if ok and self._browser else None,
            "active": self._active,
            "queued": self._waiting,
            "max_concurrency": self.limits.max_concurrency,
        }

    # ------------------------------------------------------------------ admission

    @contextlib.asynccontextmanager
    async def _slot(self):
        if self._waiting >= self.limits.max_queue:
            raise BrowseError(503, "browser is busy; try again shortly")
        self._waiting += 1
        try:
            await asyncio.wait_for(self._slots.acquire(), self.limits.queue_timeout_s)
        except TimeoutError:
            raise BrowseError(503, "browser is busy; try again shortly") from None
        finally:
            self._waiting -= 1
        self._active += 1
        try:
            yield
        finally:
            self._active -= 1
            self._served += 1
            self._slots.release()

    # ------------------------------------------------------------------ browse

    async def browse(
        self, url: str, wait_ms: int = 0, screenshot: bool = False, max_chars: int = 20_000
    ) -> dict:
        try:
            host = netguard.check_url_syntax(url)
        except ValueError as e:
            raise BrowseError(400, str(e)) from None
        try:
            await netguard.resolve_public(host)  # early, friendly refusal; enforced again for every request
        except netguard.BlockedAddress as e:
            raise BrowseError(403, f"{url} cannot be opened: {e}", [{"url": url, "reason": str(e)}]) from None
        except netguard.UnresolvableHost as e:
            raise BrowseError(502, str(e)) from None

        async with self._slot():
            started = time.monotonic()
            try:
                async with asyncio.timeout(self.limits.timeout_s):
                    result = await self._browse(url, wait_ms, screenshot, max_chars, started)
            except TimeoutError:
                raise BrowseError(504, f"page did not finish within {self.limits.timeout_s:.0f} s") from None
            log.info(
                "browse host=%s status=%s chars=%d blocked=%d %.1fs",
                urlsplit(result["final_url"]).hostname,
                result["status"],
                len(result["text"]),
                len(result["blocked"]),
                time.monotonic() - started,
            )
            return result

    async def _browse(self, url: str, wait_ms: int, screenshot: bool, max_chars: int, started: float) -> dict:
        browser = await self._ensure_browser()
        deadline = started + self.limits.timeout_s - 0.5
        async with netguard.public_client(timeout=self.limits.timeout_s) as client:
            state = _PageState(deadline=deadline, limits=self.limits, client=client)
            context = await browser.new_context(
                accept_downloads=False,
                service_workers="block",
                java_script_enabled=True,
                ignore_https_errors=False,
                bypass_csp=False,
                viewport={"width": 1280, "height": 800},
                user_agent=self._user_agent,
                locale="en-US",
                timezone_id="UTC",
                permissions=[],
            )
            try:
                await context.add_init_script(DISABLE_WEBRTC_JS)
                holder: dict[str, Page] = {}

                async def on_route(route: Route, request: Request) -> None:
                    await self._handle(route, request, state, holder.get("page"))

                async def on_ws(ws) -> None:
                    state.block(ws.url, "websockets are not allowed")
                    with contextlib.suppress(Exception):
                        await ws.close(code=1008, reason="blocked")

                await context.route(re.compile(r".*"), on_route)
                await context.route_web_socket(re.compile(r".*"), on_ws)
                page = await context.new_page()
                holder["page"] = page
                context.on("page", lambda p: p is not page and asyncio.ensure_future(p.close()))
                return await self._load_and_read(page, context, url, wait_ms, screenshot, max_chars, state)
            finally:
                with contextlib.suppress(Exception):
                    await context.close()

    @staticmethod
    def _raise_if_nav_blocked(state: _PageState) -> None:
        if state.main_nav_blocked:
            raise BrowseError(
                403,
                f"navigation to {state.main_nav_blocked} was blocked: private or internal address",
                state.blocked,
            )

    async def _navigate(self, page: Page, url: str, state: _PageState):
        """Navigate the main frame, following redirects one checked hop at a time.

        The request handler never hands a 3xx to Chromium for a main-frame navigation (Chromium would
        follow it without intercepting the next hop). It records the target and aborts; this loop then
        navigates to the target, which is intercepted and checked like any other navigation, and keeps
        page.url correct.
        """
        target = url
        for _ in range(MAX_REDIRECTS + 1):
            state.redirect_to = None
            error: PlaywrightError | None = None
            response = None
            try:
                response = await page.goto(
                    target, wait_until="domcontentloaded", timeout=state.remaining() * 1000
                )
            except PlaywrightError as e:
                error = e
            self._raise_if_nav_blocked(state)
            if state.redirect_to:
                target = state.redirect_to
                try:
                    netguard.check_url_syntax(target)
                except ValueError as e:
                    state.block(target, str(e))
                    raise BrowseError(
                        403, f"redirected to a URL that is not allowed: {e}", state.blocked
                    ) from None
                continue
            if error is not None:
                msg = str(error).splitlines()[0]
                if "Download is starting" in msg:
                    raise BrowseError(
                        415, "the URL is a file download, not a web page", state.blocked
                    ) from None
                raise BrowseError(502, f"could not load page: {msg[:300]}", state.blocked) from None
            return response
        raise BrowseError(502, "too many redirects", state.blocked)

    async def _settle(self, page: Page, state: _PageState) -> None:
        with contextlib.suppress(PlaywrightError):
            await page.wait_for_load_state("load", timeout=min(state.remaining() - 1, 5.0) * 1000)

    async def _load_and_read(
        self,
        page: Page,
        context: BrowserContext,
        url: str,
        wait_ms: int,
        screenshot: bool,
        max_chars: int,
        state: _PageState,
    ) -> dict:
        response = await self._navigate(page, url, state)
        await self._settle(page, state)
        if wait_ms:
            await page.wait_for_timeout(max(0, min(wait_ms, (state.remaining() - 2) * 1000)))
        self._raise_if_nav_blocked(state)
        if state.redirect_to:
            # A script or <meta refresh> navigation after load got a redirect: follow it the same way.
            response = await self._navigate(page, state.redirect_to, state)
            await self._settle(page, state)
            self._raise_if_nav_blocked(state)

        final_url = page.url
        if urlsplit(final_url).scheme not in netguard.ALLOWED_SCHEMES:
            raise BrowseError(502, "page ended on a non-web URL", state.blocked)
        extracted = await self._extract(page, context, max_chars, state)

        shot = None
        if screenshot:
            with contextlib.suppress(PlaywrightError):
                png = await page.screenshot(
                    type="png", full_page=False, timeout=min(state.remaining(), 5) * 1000
                )
                if len(png) <= self.limits.max_screenshot_bytes:
                    shot = base64.b64encode(png).decode()

        return {
            "final_url": final_url,
            "status": response.status if response is not None else 0,
            "title": extracted["title"],
            "text": extracted["text"],
            "truncated": extracted["truncated"],
            "links": extracted["links"],
            "screenshot_png_base64": shot,
            "blocked": state.blocked,
        }

    async def _extract(self, page: Page, context: BrowserContext, max_chars: int, state: _PageState) -> dict:
        """Run extract.js in an isolated world so page scripts cannot alter the built-ins it relies on."""
        cdp = await context.new_cdp_session(page)
        try:
            tree = await cdp.send("Page.getFrameTree")
            world = await cdp.send(
                "Page.createIsolatedWorld",
                {"frameId": tree["frameTree"]["frame"]["id"], "worldName": "virelo-extract"},
            )
            expr = f"({EXTRACT_JS})({int(max_chars)}, {int(self.limits.max_links)}, 200000)"
            res = await asyncio.wait_for(
                cdp.send(
                    "Runtime.evaluate",
                    {
                        "expression": expr,
                        "contextId": world["executionContextId"],
                        "returnByValue": True,
                        "timeout": max(500, int((state.remaining() - 1) * 1000)),
                    },
                ),
                timeout=state.remaining(),
            )
        finally:
            with contextlib.suppress(Exception):
                await cdp.detach()
        if "exceptionDetails" in res:
            raise BrowseError(502, "could not read the page content", state.blocked)
        value = res["result"].get("value") or {}
        links = [
            {"text": str(link.get("text", ""))[:200], "href": str(link.get("href", ""))[:2048]}
            for link in (value.get("links") or [])[: self.limits.max_links]
        ]
        text = str(value.get("text", ""))
        return {
            "title": str(value.get("title", ""))[:500],
            "text": text[:max_chars],
            "truncated": bool(value.get("truncated")) or len(text) > max_chars,
            "links": links,
        }

    # ------------------------------------------------------------------ request interception

    async def _handle(self, route: Route, request: Request, state: _PageState, page: Page | None) -> None:
        url = request.url
        main_nav = _is_main_frame_nav(request, page)
        try:
            scheme = urlsplit(url).scheme.lower()
            if scheme not in netguard.ALLOWED_SCHEMES:
                state.block(url, f"{scheme}: URLs are not allowed")
                if main_nav:
                    state.main_nav_blocked = url[:200]
                return await route.abort("blockedbyclient")
            if request.resource_type in ("media", "websocket", "eventsource"):
                return await route.abort("blockedbyclient")
            state.requests += 1
            if state.requests > self.limits.max_requests or state.bytes_total >= self.limits.max_page_bytes:
                return await route.abort("blockedbyclient")

            headers = {
                k: v
                for k, v in (await request.all_headers()).items()
                if not k.startswith(":") and k.lower() not in _REQ_DROP
            }
            headers["accept-encoding"] = "gzip, deflate"
            method, body = request.method, request.post_data_buffer
            for _ in range(MAX_REDIRECTS + 1):
                try:
                    netguard.check_url_syntax(url)
                except ValueError as e:
                    state.block(url, str(e))
                    if main_nav:
                        state.main_nav_blocked = url[:200]
                    return await route.abort("blockedbyclient")
                fetched = await self._fetch(state, method, url, headers, body)
                if fetched is None:  # over a size budget
                    return await route.abort("blockedbyclient")
                status, out_headers, data = fetched
                location = out_headers.get("location")
                if status in _REDIRECT_STATUSES and location:
                    target = urljoin(url, location)
                    if main_nav:
                        # Hand the hop back to the engine, which navigates to it (see Engine._navigate).
                        state.redirect_to = target
                        return await route.abort("aborted")
                    # Subresources and frames: follow here; the next iteration checks the new URL.
                    if urlsplit(target).netloc != urlsplit(url).netloc:
                        headers = {k: v for k, v in headers.items() if k.lower() not in _ORIGIN_BOUND}
                    if status in (301, 302, 303) and method not in ("GET", "HEAD"):
                        method, body = "GET", None
                        headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
                    url = target
                    continue
                return await route.fulfill(status=status, headers=out_headers, body=data)
            return await route.abort("failed")  # too many redirects
        except netguard.BlockedAddress as e:
            state.block(url, str(e))
            if main_nav:
                state.main_nav_blocked = url[:200]
            with contextlib.suppress(Exception):
                await route.abort("blockedbyclient")
        except (httpx.HTTPError, OSError, ValueError) as e:
            log.debug("request failed %s: %s", urlsplit(url).hostname, e)
            with contextlib.suppress(Exception):
                await route.abort("failed")
        except PlaywrightError:
            pass  # the page or context closed while this request was in flight

    async def _fetch(
        self, state: _PageState, method: str, url: str, headers: dict[str, str], body: bytes | None
    ) -> tuple[int, dict[str, str], bytes] | None:
        """One request through the guarded client; None if it would exceed the size budgets."""
        cap = min(self.limits.max_response_bytes, self.limits.max_page_bytes - state.bytes_total)
        async with state.client.stream(
            method, url, headers=headers, content=body, timeout=state.remaining()
        ) as r:
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) > cap:
                    state.bytes_total += len(buf)
                    return None
            state.bytes_total += len(buf)
            out: dict[str, str] = {}
            for k, v in r.headers.multi_items():
                k = k.lower()
                if k in _RESP_DROP:
                    continue
                out[k] = f"{out[k]}\n{v}" if k == "set-cookie" and k in out else v
            return r.status_code, out, bytes(buf)
