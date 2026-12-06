# SPDX-License-Identifier: AGPL-3.0-or-later
"""Job handlers. Importing this package registers every job kind."""

from virelo.inference import registry  # noqa: F401
from virelo.jobs.handlers import (
    agents,  # noqa: F401
    byok,  # noqa: F401  (external_ai.test)
    coding,  # noqa: F401
    coding_teams,  # noqa: F401  (coding.team)
    collab,  # noqa: F401
    creative,  # noqa: F401
    evals,  # noqa: F401  (eval.run)
    hub,  # noqa: F401  (hub.export, hub.fetch, hub.import)
    knowledge,  # noqa: F401
    media,  # noqa: F401
    models_benchmark,  # noqa: F401  (models.benchmark)
    social,  # noqa: F401  (social.assist, social.media.prepare, social.metrics)
    voice,  # noqa: F401  (voice.prepare; Qwen3-TTS for speech.tts)
)
