# SPDX-License-Identifier: AGPL-3.0-or-later
import hmac
import time

import pyotp

ISSUER = "Virelo"
STEP_S = 30
WINDOW = 1  # one time step either side, for clock drift


def new_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=email, issuer_name=ISSUER)


def _digits(code: str) -> str:
    return "".join(ch for ch in code if ch.isdigit())


def matched_step(secret: str, code: str, now: float | None = None) -> int | None:
    """The time step (counter) whose code this is, within the allowed window; None if it matches none.
    Callers that must refuse a replayed code record the step (see `virelo.services.auth_state.claim`)."""
    code = _digits(code)
    if len(code) != 6:
        return None
    t = pyotp.TOTP(secret, interval=STEP_S)
    current = int((time.time() if now is None else now) // STEP_S)
    for step in range(current - WINDOW, current + WINDOW + 1):
        if hmac.compare_digest(t.generate_otp(step), code):
            return step
    return None


def verify(secret: str, code: str) -> bool:
    return matched_step(secret, code) is not None
