# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every compose service is in NO_PROXY: the api, worker and migrate have HTTPS_PROXY set to the egress proxy, and
clients that honour it (the websockets library, even for ws://) would send internal traffic there, where it is
refused. On 0.5.0 that broke WebSocket connections to traefik."""

from pathlib import Path

import pytest
import yaml

COMPOSE = Path(__file__).resolve().parents[3] / "compose.yaml"


@pytest.mark.skipif(not COMPOSE.exists(), reason="compose.yaml is not next to the backend")
def test_no_proxy_names_every_service():
    doc = yaml.safe_load(COMPOSE.read_text())
    env = doc["x-backend"]["environment"]
    assert env["HTTPS_PROXY"] == "http://egress:3128"
    excluded = set(env["NO_PROXY"].split(","))
    missing = sorted(
        set(doc["services"]) - excluded - {"sandbox-image", "temporal-schema", "temporal-namespace"}
    )
    assert not missing, f"add to NO_PROXY in compose.yaml: {','.join(missing)}"
