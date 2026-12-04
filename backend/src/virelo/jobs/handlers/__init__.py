# SPDX-License-Identifier: AGPL-3.0-or-later
"""Job handlers. Importing this package registers every job kind."""

from virelo.inference import registry  # noqa: F401
from virelo.jobs.handlers import (
    agents,  # noqa: F401
    collab,  # noqa: F401
    knowledge,  # noqa: F401
    media,  # noqa: F401
)
