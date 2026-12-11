# SPDX-License-Identifier: AGPL-3.0-or-later
"""aria2c is given the egress proxy explicitly: it ignores HTTPS_PROXY, so 0.5.0-rc.4's model downloads failed."""

from virelo.inference.downloader import aria2_proxy_args


def test_no_proxy_configured():
    assert aria2_proxy_args({}) == []


def test_uppercase_https_proxy_and_no_proxy():
    assert aria2_proxy_args({"HTTPS_PROXY": "http://egress:3128", "NO_PROXY": "localhost,api"}) == [
        "--all-proxy=http://egress:3128",
        "--no-proxy=localhost,api",
    ]


def test_lowercase_wins_and_all_proxy_fallback():
    assert aria2_proxy_args({"https_proxy": "http://a:1", "HTTPS_PROXY": "http://b:2"}) == [
        "--all-proxy=http://a:1"
    ]
    assert aria2_proxy_args({"ALL_PROXY": "http://c:3"}) == ["--all-proxy=http://c:3"]
