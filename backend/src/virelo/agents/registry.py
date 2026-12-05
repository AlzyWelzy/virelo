# SPDX-License-Identifier: AGPL-3.0-or-later
"""The tool registry: every tool a custom agent can be given, with a description and a risk level.

The agent builder lists these; an agent's configuration names the tools it may use. Risk levels:

- low: reads only the user's own data or computes something (no network, no side effects);
- medium: reads from the open internet (results are untrusted text, but nothing is changed anywhere);
- high: can change something outside Virelo (send, post, delete, run). High-risk tools require approval in the
  chat by default; a workspace member can switch that off per agent.

To add a tool, write an async function (a `RunContext[ChatDeps]` first argument if it needs the user or
workspace), put its guards in the function itself, and add a `ToolInfo` here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from virelo.agents.attachment_tools import read_attachment
from virelo.agents.coding_tools import READ_TOOLS as CODE_READ_TOOLS
from virelo.agents.coding_tools import WRITE_TOOLS as CODE_WRITE_TOOLS
from virelo.agents.http_tool import http_request
from virelo.agents.knowledge_tools import search_knowledge
from virelo.agents.media_tools import create_image, create_speech, create_video
from virelo.agents.tools import calculate, current_datetime, fetch_url
from virelo.config import get_settings
from virelo.creative.tools import create_video_edit
from virelo.research.tools import browse, web_search

Risk = Literal["low", "medium", "high"]


@dataclass(frozen=True)
class ToolInfo:
    name: str
    title: str
    description: str
    risk: Risk
    category: str
    func: Callable[..., Any]

    @property
    def default_requires_approval(self) -> bool:
        return self.risk == "high"

    def public(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "risk": self.risk,
            "category": self.category,
            "default_requires_approval": self.default_requires_approval,
        }


TOOLS: list[ToolInfo] = [
    ToolInfo(
        "current_datetime",
        "Date and time",
        "Current date and time in any time zone.",
        "low",
        "utility",
        current_datetime,
    ),
    ToolInfo(
        "calculate",
        "Calculator",
        "Exact arithmetic with a safe expression evaluator.",
        "low",
        "utility",
        calculate,
    ),
    ToolInfo(
        "search_knowledge",
        "Knowledge search",
        "Hybrid search over the workspace's knowledge base, limited to the collections the agent is given.",
        "low",
        "knowledge",
        search_knowledge,
    ),
    ToolInfo(
        "read_attachment",
        "Read attachments",
        "Reads the text of files attached to a chat message (as the user; same workspace only).",
        "low",
        "knowledge",
        read_attachment,
    ),
    ToolInfo(
        "web_search",
        "Web search",
        "Searches the web through the bundled, self-hosted SearXNG. Results are untrusted.",
        "medium",
        "web",
        web_search,
    ),
    ToolInfo(
        "browse",
        "Browse a page",
        "Renders a web page in the sandboxed headless browser and returns its text.",
        "medium",
        "web",
        browse,
    ),
    ToolInfo(
        "fetch_url",
        "Fetch a URL",
        "Reads a public web page or text document (GET only, internal addresses refused).",
        "medium",
        "web",
        fetch_url,
    ),
    ToolInfo(
        "http_request",
        "HTTP request",
        "Calls a public web API with GET, POST, PUT, PATCH or DELETE. Can change data elsewhere.",
        "high",
        "web",
        http_request,
    ),
]

# Coding tools work on the code project attached to the conversation (none attached: they say so).
# Reading is low risk; anything that changes files, runs commands or commits needs approval by default.
TOOLS += [
    ToolInfo(
        f.__name__,
        f.__name__.replace("_", " ").capitalize(),
        (f.__doc__ or "").strip().splitlines()[0] if f.__doc__ else f.__name__,
        "low",
        "code",
        f,
    )
    for f in CODE_READ_TOOLS
] + [
    ToolInfo(
        f.__name__,
        f.__name__.replace("_", " ").capitalize(),
        (f.__doc__ or "").strip().splitlines()[0] if f.__doc__ else f.__name__,
        "high",
        "code",
        f,
    )
    for f in CODE_WRITE_TOOLS
]

# Video editing renders with FFmpeg on the CPU, so it exists on every install.
TOOLS.append(
    ToolInfo(
        "create_video_edit",
        "Video editor",
        "Edits existing clips, images, voice-overs, music and subtitles into a finished MP4 on this server. "
        "Uses the render quota.",
        "low",
        "media",
        create_video_edit,
    )
)

# Image, video and speech generation exist only on GPU installs (ComfyUI and speech services).
if get_settings().gpu_count > 0:
    TOOLS += [
        ToolInfo(
            "create_image",
            "Create images",
            "Generates images with the server's own image models and saves them to Files. Uses the image quota.",
            "low",
            "media",
            create_image,
        ),
        ToolInfo(
            "create_speech",
            "Text to speech",
            "Turns text into a spoken audio file in Files (Kokoro or Qwen3-TTS: preset speakers, voice design, or "
            "cloning of an existing voice profile with recorded consent). Uses the speech quota.",
            "low",
            "media",
            create_speech,
        ),
        ToolInfo(
            "create_video",
            "Create video",
            "Starts rendering a short video clip; it appears in Files when ready. Uses the video quota.",
            "low",
            "media",
            create_video,
        ),
    ]

BY_NAME: dict[str, ToolInfo] = {t.name: t for t in TOOLS}
assert len(BY_NAME) == len(TOOLS), "duplicate tool names in the registry"


def known(names: list[str]) -> list[str]:
    """The names that exist in the registry, de-duplicated, in registry order."""
    wanted = set(names)
    return [t.name for t in TOOLS if t.name in wanted]


def risk_of(name: str) -> Risk | None:
    t = BY_NAME.get(name)
    return t.risk if t else None
