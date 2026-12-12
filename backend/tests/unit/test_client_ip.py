# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where the visitor's address comes from (VIRELO_CLIENT_IP_SOURCE): Cloudflare's header, X-Forwarded-For
behind trusted proxies, or the address Traefik saw. Forged headers never win, and only addresses come back."""

from __future__ import annotations

import pytest
from starlette.requests import Request

from virelo.api import deps
from virelo.config import get_settings


def req(headers: list[tuple[str, str]], peer: str = "172.20.0.4") -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers],
            "client": (peer, 40000),
        }
    )


@pytest.fixture
def source(monkeypatch):
    def set_(mode: str, trusted: str | None = None) -> None:
        monkeypatch.setenv("VIRELO_CLIENT_IP_SOURCE", mode)
        if trusted is not None:
            monkeypatch.setenv("VIRELO_TRUSTED_PROXIES", trusted)
        get_settings.cache_clear()

    yield set_
    get_settings.cache_clear()


def test_cloudflare_is_the_default(monkeypatch):
    monkeypatch.delenv("VIRELO_CLIENT_IP_SOURCE", raising=False)
    get_settings.cache_clear()
    assert (
        deps.client_ip(req([("CF-Connecting-IP", "203.0.113.5"), ("X-Real-IP", "10.0.0.2")])) == "203.0.113.5"
    )
    assert deps.client_ip(req([("X-Real-IP", "198.51.100.9")])) == "198.51.100.9"
    assert deps.client_ip(req([("CF-Connecting-IP", "not an address<script>")])) == "172.20.0.4"
    get_settings.cache_clear()


def test_x_forwarded_for_skips_trusted_proxies_from_the_right(source):
    source("x-forwarded-for")
    # client forged an entry; Cloudflare / nginx appended the real address; Traefik appended the Docker gateway
    r = req([("X-Forwarded-For", "1.2.3.4, 203.0.113.7, 172.18.0.1"), ("CF-Connecting-IP", "9.9.9.9")])
    assert deps.client_ip(r) == "203.0.113.7"
    # several headers are one list; loopback (a proxy on the host) is trusted too
    r = req([("X-Forwarded-For", "5.6.7.8"), ("X-Forwarded-For", "198.51.100.2, 127.0.0.1, 172.18.0.1")])
    assert deps.client_ip(r) == "198.51.100.2"
    # X-Real-IP and CF-Connecting-IP mean nothing in this mode
    assert deps.client_ip(req([("X-Real-IP", "8.8.8.8"), ("X-Forwarded-For", "172.18.0.1")])) == "172.18.0.1"
    assert deps.client_ip(req([("X-Real-IP", "8.8.8.8")])) == "172.20.0.4"
    # garbage stops the walk at the last proxy instead of returning a client-chosen string
    assert deps.client_ip(req([("X-Forwarded-For", "evil, 127.0.0.1, 172.18.0.1")])) == "127.0.0.1"


def test_x_forwarded_for_with_an_operator_proxy(source):
    source("x-forwarded-for", "127.0.0.0/8,172.16.0.0/12,192.168.1.10/32")
    r = req([("X-Forwarded-For", "6.6.6.6, 203.0.113.9, 192.168.1.10, 172.18.0.1")])
    assert deps.client_ip(r) == "203.0.113.9"
    source("x-forwarded-for", "127.0.0.0/8,172.16.0.0/12")
    assert deps.client_ip(r) == "192.168.1.10"  # an untrusted proxy is the client


def test_direct_uses_what_traefik_saw(source):
    source("direct")
    assert deps.client_ip(
        req([("X-Forwarded-For", "1.2.3.4, 203.0.113.11"), ("CF-Connecting-IP", "9.9.9.9")])
    ) == ("203.0.113.11")
    assert deps.client_ip(req([])) == "172.20.0.4"
    assert deps.client_ip(req([("X-Forwarded-For", "2001:db8::5")])) == "2001:db8::5"


def test_bad_source_is_refused(source):
    with pytest.raises(ValueError):
        source("anything")
        get_settings()
