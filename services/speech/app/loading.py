# SPDX-License-Identifier: AGPL-3.0-or-later
"""Loading a model, and loading it again later when that failed.

A model can fail to load for a reason that passes: on a GPU shared with the language model (one-GPU
installs), the language model may hold the memory while it restarts with new settings, and CUDA reports
"out of memory". Without another attempt the service stayed unhealthy until someone restarted it.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable

log = logging.getLogger("virelo.speech")

# Seconds between attempts: soon at first, then every five minutes for as long as the service runs.
RETRY_DELAYS = (15, 30, 60, 120, 300)


def load_with_retry(
    name: str,
    fn: Callable[[], object],
    state: dict,
    *,
    delays: Iterable[float] = RETRY_DELAYS,
    sleep: Callable[[float], None] = time.sleep,
    forever: bool = True,
) -> bool:
    """Call `fn` until it succeeds, recording progress in `state` (ready, error, load_seconds, attempts).

    Returns True once loaded. With forever=False it gives up after the listed delays and returns False."""
    delays = list(delays)
    attempt = 0
    while True:
        attempt += 1
        state["attempts"] = attempt
        start = time.monotonic()
        try:
            fn()
        except Exception as e:  # any failure: report it and try again later
            state["error"] = f"{type(e).__name__}: {e}"
            wait = delays[min(attempt - 1, len(delays) - 1)] if delays else None
            if wait is None or (not forever and attempt > len(delays)):
                log.exception("%s model failed to load", name)
                return False
            if attempt == 1:
                log.exception("%s model failed to load; trying again in %ss", name, wait)
            else:
                log.warning(
                    "%s model failed to load again (%s); next attempt in %ss", name, state["error"], wait
                )
            sleep(wait)
            continue
        state.update(ready=True, error=None, load_seconds=round(time.monotonic() - start, 1))
        log.info("%s model loaded in %.1fs%s", name, time.monotonic() - start,
                 f" (attempt {attempt})" if attempt > 1 else "")  # fmt: skip
        return True
