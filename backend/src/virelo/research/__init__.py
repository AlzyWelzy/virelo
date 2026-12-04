# SPDX-License-Identifier: AGPL-3.0-or-later
"""Web research: search through the self-hosted SearXNG and read pages through the sandboxed browser service.

`client` holds the async HTTP clients for both services; `tools` holds the agent tool functions built on them
(`RESEARCH_TOOLS`).
"""

from virelo.research.client import BrowserClient, BrowserError, SearchError, SearxngClient
from virelo.research.tools import RESEARCH_TOOLS, browse, web_search

__all__ = [
    "RESEARCH_TOOLS",
    "BrowserClient",
    "BrowserError",
    "SearchError",
    "SearxngClient",
    "browse",
    "web_search",
]
