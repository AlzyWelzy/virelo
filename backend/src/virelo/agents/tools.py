# SPDX-License-Identifier: AGPL-3.0-or-later
"""General-purpose tools available to the chat agent.

Permissions are enforced here, in code: the URL fetcher refuses private and internal addresses (so a
prompt-injected page cannot make Virelo read its own internal services), caps size and time, and only
speaks http(s).
"""

from __future__ import annotations

import ast
import asyncio
import ipaddress
import math
import operator
import socket
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpcore
import httpx

from virelo.egress.client import dial

# ---------------------------------------------------------------------------- date/time


async def current_datetime(timezone: str = "UTC") -> str:
    """Return the current date and time.

    Args:
        timezone: IANA time zone name, e.g. "UTC", "Asia/Kolkata", "America/New_York".
    """
    try:
        tz = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return f"Unknown time zone {timezone!r}. Use an IANA name such as 'Europe/Berlin'."
    now = datetime.now(tz)
    return now.strftime(f"%A %d %B %Y, %H:%M:%S ({timezone}, UTC%z)")


# ---------------------------------------------------------------------------- calculator

_BIN = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCS = {
    "sqrt": math.sqrt,
    "log": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "exp": math.exp,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
    "factorial": math.factorial,
    "min": min,
    "max": max,
}
_CONSTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def _eval(node: ast.AST, depth: int = 0) -> float | int:
    if depth > 50:
        raise ValueError("expression too deep")
    if isinstance(node, ast.Expression):
        return _eval(node.body, depth + 1)
    if (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ):
        return node.value
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        left, right = _eval(node.left, depth + 1), _eval(node.right, depth + 1)
        if isinstance(node.op, ast.Pow) and (abs(right) > 1000 or abs(left) > 1e12):
            raise ValueError("exponent too large")
        return _BIN[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_eval(node.operand, depth + 1))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCS
        and not node.keywords
    ):
        args = [_eval(a, depth + 1) for a in node.args]
        if node.func.id == "factorial" and (args[0] > 500):
            raise ValueError("factorial argument too large")
        return _FUNCS[node.func.id](*args)
    raise ValueError(f"unsupported syntax: {ast.dump(node)[:60]}")


async def calculate(expression: str) -> str:
    """Evaluate an arithmetic expression exactly as written and return the result.

    Supports + - * / // % **, parentheses, constants pi, e, tau and functions sqrt, log, log10, log2,
    exp, sin, cos, tan, asin, acos, atan, abs, round, floor, ceil, factorial, min, max.

    Args:
        expression: For example "(12.5 * 3) ** 2 / sqrt(7)".
    """
    if len(expression) > 500:
        return "Expression too long."
    try:
        value = _eval(ast.parse(expression, mode="eval"))
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, TypeError) as e:
        return f"Could not evaluate: {e}"
    return f"{expression} = {value}"


# ---------------------------------------------------------------------------- web fetch

MAX_BYTES = 2_000_000
MAX_CHARS = 20_000


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "template"}
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article", "pre"}

    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs) -> None:  # type: ignore[override]
        if tag in self.SKIP:
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.out.append(data)

    def text(self) -> str:
        lines = [" ".join(line.split()) for line in "".join(self.out).splitlines()]
        return "\n".join(line for line in lines if line)


def _is_public_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not (addr.is_multicast or addr.is_reserved)


async def _resolve_public(host: str) -> list[str]:
    """Resolve host and return its addresses, refusing if any of them is private/internal."""
    if not host:
        raise ValueError("missing host")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
        ips = [str(literal)]
    except ValueError:
        infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(i[4][0] for i in infos))
    if not ips or not all(_is_public_ip(ip) for ip in ips):
        raise ValueError("this address is private or internal and cannot be fetched")
    return ips


class _PublicOnlyBackend(httpcore.AsyncNetworkBackend):
    """Resolves and checks the address at connect time, then dials that exact IP.

    Checking a name and then letting the HTTP client resolve it again would let a DNS-rebinding server
    answer with a public address first and an internal one second. TLS still verifies the original
    host name (httpcore passes it as server_hostname when it upgrades the stream).
    """

    def __init__(self) -> None:
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):  # type: ignore[override]
        ips = await _resolve_public(host)
        last: Exception | None = None
        for ip in ips:
            try:
                return await dial(
                    self._inner,
                    ip,
                    port,
                    error=httpcore.ConnectError,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout, OSError) as e:
                last = e
        raise httpcore.ConnectError(str(last) if last else "connection failed")

    async def connect_unix_socket(self, *a, **kw):  # type: ignore[override]
        raise httpcore.ConnectError("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _public_transport() -> httpx.AsyncHTTPTransport:
    transport = httpx.AsyncHTTPTransport(trust_env=False, retries=0)
    # httpx does not expose network_backend; rebuild its pool with the guarded backend.
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=httpx.create_ssl_context(), max_connections=10, network_backend=_PublicOnlyBackend()
    )
    return transport


async def fetch_url(url: str) -> str:
    """Fetch a public web page or text document and return its readable text (truncated).

    Use this to read a specific URL the user mentioned or that you need for an answer. Internal and private
    network addresses are refused. Needs internet access.

    Args:
        url: An absolute http:// or https:// URL.
    """
    current = url
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(15.0),
            follow_redirects=False,
            trust_env=False,
            transport=_public_transport(),
            headers={"User-Agent": "VireloBot/0.1 (+self-hosted AI assistant)"},
        ) as c:
            for _ in range(5):
                p = urlparse(current)
                if p.scheme not in ("http", "https"):
                    return "Only http and https URLs can be fetched."
                await _resolve_public(p.hostname or "")  # early, friendly refusal; enforced again at connect
                async with c.stream("GET", current) as r:
                    if r.is_redirect and r.headers.get("location"):
                        current = urljoin(current, r.headers["location"])
                        continue
                    ctype = r.headers.get("content-type", "")
                    if not any(t in ctype for t in ("text/", "json", "xml", "javascript")):
                        return f"{current} returned {ctype or 'unknown content'}, which is not text."
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES:
                            break
                    text = body.decode(r.encoding or "utf-8", errors="replace")
                    status = r.status_code
                break
            else:
                return "Too many redirects."
    except (httpx.HTTPError, httpcore.ConnectError, ValueError, OSError) as e:
        return f"Could not fetch {url}: {e}"
    title = ""
    if "html" in ctype:
        ex = _TextExtractor()
        ex.feed(text)
        title, text = ex.title.strip(), ex.text()
    truncated = len(text) > MAX_CHARS
    text = text[:MAX_CHARS]
    head = f"URL: {current}\nStatus: {status}\n" + (f"Title: {title}\n" if title else "")
    return head + "\n" + text + ("\n\n[truncated]" if truncated else "")


ALL_TOOLS = [current_datetime, calculate, fetch_url]
