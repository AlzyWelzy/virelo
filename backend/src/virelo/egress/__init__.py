# SPDX-License-Identifier: AGPL-3.0-or-later
"""Outbound connections leave through the egress proxy.

- `client.dial`: how the SSRF-guarded HTTP transports open a connection. The guard resolves and checks the
  host first, then asks the proxy for a tunnel to the exact address it checked (`CONNECT <ip>:<port>`).
- `proxy`: the proxy itself (`virelo-egress`), a separate container that is attached only to the internet-facing
  `egress` network and to the internal `outbound` network it shares with the api and the worker. It checks the
  address again, and it cannot reach Virelo's internal services even if a check were wrong: it is not on their
  networks.
"""
