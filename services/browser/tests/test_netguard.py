# SPDX-License-Identifier: AGPL-3.0-or-later
"""The address and URL checks, without a browser."""

from __future__ import annotations

import pytest

from app import netguard


@pytest.mark.parametrize(
    "ip, public",
    [
        ("8.8.8.8", True),
        ("1.1.1.1", True),
        ("2606:4700:4700::1111", True),
        ("::ffff:8.8.8.8", True),
        ("127.0.0.1", False),
        ("127.1.2.3", False),
        ("10.0.0.5", False),
        ("172.18.0.3", False),  # docker networks
        ("192.168.1.1", False),
        ("169.254.169.254", False),  # cloud metadata
        ("100.64.0.1", False),  # CGNAT
        ("100.127.255.254", False),
        ("0.0.0.0", False),
        ("198.18.0.1", False),  # benchmarking
        ("192.0.2.1", False),  # documentation
        ("::1", False),
        ("::", False),
        ("fd00::1", False),
        ("fe80::1", False),
        ("fe80::1%eth0", False),
        ("::ffff:127.0.0.1", False),  # IPv4-mapped loopback
        ("::ffff:10.0.0.1", False),
        ("::ffff:169.254.169.254", False),
        ("2002:7f00:1::", False),  # 6to4 wrapping 127.0.0.1
        ("2002:a9fe:a9fe::1", False),  # 6to4 wrapping 169.254.169.254
        ("64:ff9b::7f00:1", False),  # NAT64 wrapping 127.0.0.1
        ("64:ff9b::a00:1", False),  # NAT64 wrapping 10.0.0.1
        ("224.0.0.1", False),
        ("ff02::1", False),
        ("240.0.0.1", False),
        ("255.255.255.255", False),
    ],
)
def test_public_ip_classification(ip, public):
    assert netguard.is_public_ip(ip) is public


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "chrome://settings",
        "chrome-extension://abc/x",
        "javascript:alert(1)",
        "data:text/html,<h1>x</h1>",
        "view-source:http://example.com/",
        "about:blank",
        "ftp://example.com/",
        "gopher://127.0.0.1:6379/_INFO",
        "ws://example.com/",
        "blob:http://example.com/uuid",
        "http:///nohost",
        "http://user:pass@example.com/",
        "http://example.com:99999/",
        "http://" + "a" * 5000 + ".com/",
    ],
)
def test_url_syntax_refusals(url):
    with pytest.raises(ValueError):
        netguard.check_url_syntax(url)


@pytest.mark.parametrize(
    "host",
    [
        "127.0.0.1",
        "localhost",
        "[::1]",
        "169.254.169.254",
        "10.1.2.3",
        "0x7f000001",
        "2130706433",
        "0",
        "[::ffff:7f00:1]",
    ],
)
async def test_resolve_refuses_internal(host):
    with pytest.raises(netguard.BlockedAddress):
        await netguard.resolve_public(host)


async def test_unresolvable_is_distinct():
    with pytest.raises(netguard.UnresolvableHost):
        await netguard.resolve_public("does-not-exist.invalid")
