# SPDX-License-Identifier: AGPL-3.0-or-later
import logging

import uvicorn

from virelo.config import get_settings


def main() -> None:
    logging.basicConfig(
        level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    uvicorn.run(
        "virelo.api.app:create_app",
        factory=True,
        host="0.0.0.0",
        port=8000,
        workers=2,
        proxy_headers=True,
        forwarded_allow_ips="*",
        access_log=False,
        timeout_graceful_shutdown=20,
    )
