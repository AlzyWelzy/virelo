# SPDX-License-Identifier: AGPL-3.0-or-later
"""How an agent turns a model ref (`byok:<kind>:<provider>:<model>`) into a model.

Pydantic AI's `ResolveModelId` capability resolves model-name strings on both sides of the Temporal boundary:

- in workflow code it must not do I/O, so it returns the planning model (same class and profile, no key);
- in the model activity, where the request is sent, it loads the provider as the run's user (row-level
  security), re-checks the installation switch, decrypts the key and builds the real model.

So the choice is in the workflow's input and history (deterministic replays), and the key never is: it exists
only in the activity's memory for the duration of the request. Agents add `byok_capability()` to their
capabilities; any other model string falls through to Pydantic AI's default resolution.
"""

from __future__ import annotations

from typing import Any

from pydantic_ai.capabilities import ResolveModelId
from pydantic_ai.models import Model, ModelResolutionContext

from virelo.byok.catalog import is_ref, parse_ref
from virelo.byok.errors import ERROR_TYPE, ExternalModelUnavailable

# Imported here, not when first needed: the workflow sandbox would re-import it (and its dependencies) inside
# the workflow otherwise. This module is imported where the agents are defined, outside any workflow.
from virelo.byok.models import planning_model


async def resolve(ctx: ModelResolutionContext[Any], model_id: str) -> Model | None:
    if not is_ref(model_id):
        return None
    from temporalio import activity, workflow

    if workflow.in_workflow():
        try:
            r = parse_ref(model_id)
            return planning_model(r.kind, r.model)
        except Exception as e:  # a malformed choice fails the turn clearly, not the workflow task forever
            from temporalio.exceptions import ApplicationError

            raise ApplicationError(
                f"The chosen external model cannot be used: {e}", type=ERROR_TYPE, non_retryable=True
            ) from None
    deps = ctx.deps
    user_id, workspace_id = (
        str(getattr(deps, "user_id", "") or ""),
        str(getattr(deps, "workspace_id", "") or ""),
    )
    if not user_id or not workspace_id:
        raise ExternalModelUnavailable("An external model needs a user and a workspace.")
    from virelo.byok.service import open_model

    try:
        return await open_model(user_id, workspace_id, model_id)
    except ExternalModelUnavailable as e:
        if activity.in_activity():
            from temporalio.exceptions import ApplicationError

            raise ApplicationError(str(e), type=ERROR_TYPE, non_retryable=True) from None
        raise


def byok_capability() -> ResolveModelId[Any]:
    """A fresh capability for one agent (capabilities are bound to the agent they are attached to)."""
    return ResolveModelId(resolve)
