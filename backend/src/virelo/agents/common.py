# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared agent plumbing: the local model and the Temporal durability settings every agent uses."""

from __future__ import annotations

from datetime import timedelta

from pydantic_ai.durable_exec.temporal import TemporalDurability
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.vllm import VLLMProvider
from temporalio.common import RetryPolicy
from temporalio.workflow import ActivityConfig

from virelo.config import get_settings


def build_model() -> OpenAIChatModel:
    s = get_settings()
    return OpenAIChatModel(s.llm_model, provider=VLLMProvider(base_url=s.llm_base_url, api_key=s.llm_api_key))


def make_durability(event_stream_topic: str | None = None) -> TemporalDurability:
    """Model and tool calls run as Temporal activities, so a crashed worker resumes instead of losing work."""
    return TemporalDurability(
        event_stream_topic=event_stream_topic,
        # The model server can be briefly unavailable (host boot, model reload, OOM restart). Keep retrying
        # with backoff for up to 20 minutes rather than failing the user's run; a vLLM cold start takes ~90 s.
        model_activity_config=ActivityConfig(
            start_to_close_timeout=timedelta(minutes=10),
            schedule_to_close_timeout=timedelta(minutes=20),
            retry_policy=RetryPolicy(
                maximum_attempts=0,
                initial_interval=timedelta(seconds=2),
                backoff_coefficient=2.0,
                maximum_interval=timedelta(seconds=30),
            ),
        ),
        activity_config=ActivityConfig(
            start_to_close_timeout=timedelta(minutes=3),
            retry_policy=RetryPolicy(maximum_attempts=3, initial_interval=timedelta(seconds=2)),
        ),
    )
