# SPDX-License-Identifier: AGPL-3.0-or-later
"""Python SDK for Virelo, the free, self-hosted AI operating system.

from virelo import Client

with Client("https://virelo.example.org", api_key="vk_...") as v:
    print(v.chat.ask("Summarise our onboarding notes").answer)
"""

from virelo._core import (
    APIConnectionError,
    APIError,
    AuthenticationError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitError,
    ServerError,
    ValidationError,
    VireloError,
)
from virelo._version import __version__
from virelo.aio import AsyncChatStream, AsyncClient
from virelo.client import ChatStream, Client
from virelo.models import (
    Asset,
    ChatResult,
    Checkpoint,
    Chunk,
    CodeProject,
    CodeSession,
    Collection,
    Conversation,
    ConversationDetail,
    Document,
    EnvVar,
    Event,
    EventType,
    Job,
    JobKind,
    Me,
    Message,
    Port,
    Process,
    Run,
    RunEvent,
    SearchHit,
    Upload,
    User,
    Webhook,
    WebhookDelivery,
    Workspace,
)
from virelo.webhooks import WebhookSignatureError, construct_event, verify_signature

__all__ = [
    "APIConnectionError",
    "APIError",
    "Asset",
    "AsyncChatStream",
    "AsyncClient",
    "AuthenticationError",
    "ChatResult",
    "ChatStream",
    "Checkpoint",
    "Chunk",
    "Client",
    "CodeProject",
    "CodeSession",
    "Collection",
    "ConflictError",
    "Conversation",
    "ConversationDetail",
    "Document",
    "EnvVar",
    "Event",
    "EventType",
    "Job",
    "JobKind",
    "Me",
    "Message",
    "NotFoundError",
    "PermissionDeniedError",
    "Port",
    "Process",
    "RateLimitError",
    "Run",
    "RunEvent",
    "SearchHit",
    "ServerError",
    "Upload",
    "User",
    "ValidationError",
    "VireloError",
    "Webhook",
    "WebhookDelivery",
    "WebhookSignatureError",
    "Workspace",
    "__version__",
    "construct_event",
    "verify_signature",
]
