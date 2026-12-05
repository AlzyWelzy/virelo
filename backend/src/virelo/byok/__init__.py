# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bring-your-own-key external AI providers, off by default (decision D-29, docs/EXTERNAL_PROVIDERS.md).

Virelo never pays for, proxies or ships access to an AI service. An administrator may allow workspaces to use
external providers with their own keys; until then nothing in this package reaches the network, and keys that
were stored earlier stay inert (they are kept, encrypted, but never used).
"""
