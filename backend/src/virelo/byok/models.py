# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pydantic AI models for external providers, built from the provider's own model and provider classes.

`build_model` is called where the request is sent (a Temporal activity, or a job): it gets the decrypted key and
an SSRF-guarded `httpx2` client, and returns the model wrapped in `ExternalModel`, which turns provider errors
into clear, non-retryable failures (errors.py).

`planning_model` is what a workflow sees for the same choice: the same model class, so its profile (tool and
schema handling, provider name) is exactly the real one, but with no key and an HTTP client that refuses to send
anything. Pydantic AI's Temporal integration never sends requests from workflow code (they go through the model
activity, where `build_model` runs), so it is only consulted for the request's shape.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from functools import lru_cache
from typing import Any

import httpx2
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

from virelo.byok.catalog import KINDS
from virelo.byok.errors import ERROR_TYPE, friendly
from virelo.byok.http import make_client

NO_KEY = "no-key"  # what an OpenAI-compatible server without authentication gets as its bearer token


class ExternalModelFailed(Exception):
    """An external request failed (outside a Temporal activity); the message is safe to show and store."""


def _provider_and_model(
    kind: str, model: str, *, key: str, base_url: str, client: httpx2.AsyncClient
) -> Model:
    spec = KINDS[kind]
    if kind in ("openai_compatible", "openai"):
        from pydantic_ai.models.openai import OpenAIChatModel
        from pydantic_ai.providers.openai import OpenAIProvider

        url = base_url if kind == "openai_compatible" else spec.endpoint
        return OpenAIChatModel(
            model, provider=OpenAIProvider(base_url=url, api_key=key or NO_KEY, http_client=client)
        )
    if kind == "anthropic":
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        return AnthropicModel(
            model, provider=AnthropicProvider(api_key=key, base_url=spec.endpoint, http_client=client)
        )
    if kind == "google":
        from pydantic_ai.models.google import GoogleModel
        from pydantic_ai.providers.google import GoogleProvider

        return GoogleModel(
            model, provider=GoogleProvider(api_key=key, base_url=spec.endpoint, http_client=client)
        )
    if kind == "mistral":
        from pydantic_ai.models.mistral import MistralModel
        from pydantic_ai.providers.mistral import MistralProvider

        return MistralModel(
            model, provider=MistralProvider(api_key=key, base_url=spec.endpoint, http_client=client)
        )
    if kind == "openrouter":
        from pydantic_ai.models.openrouter import OpenRouterModel
        from pydantic_ai.providers.openrouter import OpenRouterProvider

        return OpenRouterModel(
            model, provider=OpenRouterProvider(api_key=key, base_url=spec.endpoint, http_client=client)
        )
    raise ValueError(f"unknown provider kind {kind!r}")


def _is_provider_failure(e: BaseException) -> bool:
    return isinstance(e, ModelAPIError | httpx2.HTTPError | TimeoutError | ConnectionError)


class ExternalModel(WrapperModel):
    """The real provider model. Provider failures become one clear, non-retryable error that never quotes the
    key; everything else (for example an unexpected answer the agent may retry) passes through unchanged."""

    def __init__(self, wrapped: Model, *, provider_label: str, secret: str) -> None:
        super().__init__(wrapped)
        self._label = provider_label
        self._secret = secret

    def _fail(self, e: BaseException) -> BaseException:
        msg = friendly(e, self._label, self._secret)
        from temporalio import activity

        if activity.in_activity():
            from temporalio.exceptions import ApplicationError

            return ApplicationError(msg, type=ERROR_TYPE, non_retryable=True)
        return ExternalModelFailed(msg)

    async def request(
        self,
        messages: list[Any],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> Any:
        try:
            return await self.wrapped.request(messages, model_settings, model_request_parameters)
        except Exception as e:
            if _is_provider_failure(e):
                raise self._fail(e) from None
            raise

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[Any],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: Any = None,
    ) -> AsyncGenerator[Any]:
        try:
            async with self.wrapped.request_stream(
                messages, model_settings, model_request_parameters, run_context
            ) as stream:
                yield stream
        except Exception as e:
            if _is_provider_failure(e):
                raise self._fail(e) from None
            raise


def build_model(
    kind: str,
    model: str,
    *,
    key: str,
    base_url: str = "",
    provider_label: str = "",
    private_hosts: frozenset[str] = frozenset(),
    transport: httpx2.AsyncBaseTransport | None = None,
) -> ExternalModel:
    """The model for a request. `transport` is for tests (httpx2.MockTransport); production uses the guarded one.

    Fixed providers never get the private-host allowance: only an OpenAI-compatible base URL may use it.
    """
    hosts = private_hosts if kind == "openai_compatible" else frozenset()
    client = make_client(hosts, transport=transport)
    inner = _provider_and_model(kind, model, key=key, base_url=base_url, client=client)
    return ExternalModel(inner, provider_label=provider_label or KINDS[kind].label, secret=key)


class _NoNetwork(httpx2.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        raise RuntimeError("external models send requests from Temporal activities only")


@lru_cache(maxsize=1)
def _no_network_client() -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=_NoNetwork())


@lru_cache(maxsize=256)
def planning_model(kind: str, model: str) -> Model:
    """The workflow-side stand-in for an external model: the real class and profile, no key, no network."""
    return _provider_and_model(
        kind,
        model,
        key="unused-in-workflow",
        base_url="https://workflow.invalid/v1",
        client=_no_network_client(),
    )
