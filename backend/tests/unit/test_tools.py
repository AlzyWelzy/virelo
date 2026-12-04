# SPDX-License-Identifier: AGPL-3.0-or-later
"""Agent tools: the calculator must be exact and safe; the fetcher must never reach internal addresses."""

from __future__ import annotations

import http.server
import threading

import pytest

from virelo.agents import tools


@pytest.mark.parametrize(
    "expr, expected",
    [
        ("1234.5 * 987.25", "1218760.125"),
        ("2 ** 10", "1024"),
        ("(12.5 * 3) ** 2", "1406.25"),
        ("17 // 5 + 17 % 5", "5"),
        ("-3 + +4", "1"),
        ("max(3, 9, 4) - min(2, 8)", "7"),
        ("factorial(10)", "3628800"),
        ("round(pi, 4)", "3.1416"),
        ("sqrt(144)", "12.0"),
    ],
)
async def test_calculate_exact(expr, expected):
    assert await tools.calculate(expr) == f"{expr} = {expected}"


@pytest.mark.parametrize(
    "expr",
    [
        "__import__('os').system('id')",
        "().__class__.__bases__",
        "open('/etc/passwd')",
        "x + 1",
        "lambda: 1",
        "[1, 2]",
        "'a' * 3",
        "True + 1",
        "sqrt(x=4)",
        "2 ** 100000",
        "(10 ** 13) ** 2",
        "factorial(100000)",
        "1 / 0",
        "-" * 200 + "1",
        "1" + "+1" * 300,
    ],
)
async def test_calculate_refuses_unsafe_or_huge(expr):
    out = await tools.calculate(expr)
    assert out.startswith(("Could not evaluate", "Expression too long")), out


async def test_current_datetime():
    assert "UTC" in await tools.current_datetime()
    assert "Asia/Kolkata, UTC+0530" in await tools.current_datetime("Asia/Kolkata")
    assert (await tools.current_datetime("Mars/Olympus")).startswith("Unknown time zone")
    assert (await tools.current_datetime("../../etc/passwd")).startswith("Unknown time zone")


@pytest.mark.parametrize(
    "ip, public",
    [
        ("8.8.8.8", True),
        ("1.1.1.1", True),
        ("2606:4700:4700::1111", True),
        ("127.0.0.1", False),
        ("10.0.0.5", False),
        ("172.18.0.3", False),  # docker networks
        ("192.168.1.1", False),
        ("169.254.169.254", False),  # cloud metadata
        ("100.64.0.1", False),  # CGNAT
        ("0.0.0.0", False),
        ("::1", False),
        ("fd00::1", False),
        ("fe80::1", False),
        ("::ffff:127.0.0.1", False),  # IPv4-mapped loopback
        ("::ffff:10.0.0.1", False),
        ("224.0.0.1", False),
        ("240.0.0.1", False),
    ],
)
def test_public_ip_classification(ip, public):
    assert tools._is_public_ip(ip) is public


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost:8000/api/health/ready",
        "http://[::1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.1.2.3/",
        "http://0x7f000001/",
        "http://2130706433/",
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
        "ftp://example.com/",
    ],
)
async def test_fetch_refuses_internal_and_non_http(url):
    out = await tools.fetch_url(url)
    assert out.startswith(("Could not fetch", "Only http and https")), out


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()
        self.wfile.write(b"internal secret")

    def log_message(self, *a):
        pass


async def test_connect_time_guard_blocks_dns_rebinding(monkeypatch):
    """Even if the early check is fooled (a rebinding DNS answer), the connection itself is refused."""
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    calls = {"n": 0}
    real = tools._resolve_public

    async def rebinding(host):
        calls["n"] += 1
        if calls["n"] == 1:  # first lookup (early check) says "public"...
            return ["93.184.215.14"]
        return await real("127.0.0.1")  # ...the lookup at connect time sees the real, internal address

    monkeypatch.setattr(tools, "_resolve_public", rebinding)
    try:
        out = await tools.fetch_url(f"http://rebind.example:{port}/")
    finally:
        srv.shutdown()
    assert "internal secret" not in out
    assert out.startswith("Could not fetch"), out
    assert calls["n"] >= 2


async def test_redirect_to_internal_is_refused(monkeypatch):
    """A public page redirecting to an internal address must not be followed."""

    class Redirect(_Handler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:1/secret")
            self.end_headers()

    srv = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    port = srv.server_address[1]
    real = tools._resolve_public

    async def allow_test_server(host):
        # Treat the test server's name as public; everything else uses the real check.
        return ["127.0.0.1"] if host == "public.test" else await real(host)

    monkeypatch.setattr(tools, "_resolve_public", allow_test_server)
    # Route the "public" name to the local test server at connect time.
    try:
        out = await tools.fetch_url(f"http://public.test:{port}/")
    finally:
        srv.shutdown()
    assert out.startswith("Could not fetch") and "private or internal" in out, out


def test_tools_registered():
    names = {t.__name__ for t in tools.ALL_TOOLS}
    assert names == {"current_datetime", "calculate", "fetch_url"}
