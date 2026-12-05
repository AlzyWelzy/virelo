# SPDX-License-Identifier: AGPL-3.0-or-later
"""Installing a package from a real public Hub index (the example index on the project's GitHub Pages).

Opt-in, because it adds a public index for the duration of the test and downloads from it:

    VIRELO_E2E_EXTERNAL=1 infrastructure/tests/e2e.sh tests/e2e/test_hub_public_index.py

An administrator adds the index; the refresh job fetches it over the SSRF-safe transport (through the egress
proxy when the stack has one); a workspace browses it, downloads `virelo-examples`, previews it (the
signature inside the package is verified, the sha256 must match the index), applies it and uninstalls it
again. The index is removed at the end. Another index can be tested with VIRELO_E2E_HUB_INDEX=<https URL>
and VIRELO_E2E_HUB_PACKAGE=<name>.
"""

from __future__ import annotations

import os
import time

import pytest

from tests.e2e.test_hub import wait_import
from tests.e2e.test_m1_flow import owner_db, reset_rate_limits, signup_and_activate  # noqa: F401
from tests.e2e.test_m2_flow import admin_client

INDEX = os.environ.get("VIRELO_E2E_HUB_INDEX", "https://alzywelzy.github.io/virelo/hub/index.json")
PACKAGE = os.environ.get("VIRELO_E2E_HUB_PACKAGE", "virelo-examples")

pytestmark = pytest.mark.skipif(
    os.environ.get("VIRELO_E2E_EXTERNAL") != "1",
    reason="downloads from a public index; set VIRELO_E2E_EXTERNAL=1",
)


def test_install_from_public_index(owner_db):  # noqa: F811
    admin = admin_client(owner_db)
    policy = admin.get("/api/admin/hub").json()["policy"]
    if not (policy["allow_imports"] and policy["allow_index_installs"]):
        pytest.skip("index installs are turned off by the Hub policy on this installation")
    for s in admin.get("/api/admin/hub/sources").json():  # left over from an interrupted run
        if s["url"] == INDEX:
            admin.delete(f"/api/admin/hub/sources/{s['id']}")
    r = admin.post("/api/admin/hub/sources", json={"url": INDEX, "name": "e2e public index"})
    assert r.status_code == 201, r.text
    src = r.json()
    try:
        assert src["refresh_started"]
        deadline = time.time() + 120
        while time.time() < deadline:
            src = next(s for s in admin.get("/api/admin/hub/sources").json() if s["id"] == src["id"])
            if src["status"] not in ("pending", "fetching"):
                break
            time.sleep(2)
        assert src["status"] == "ok" and src["package_count"] >= 1 and not src["error"], src

        _, alice = signup_and_activate(owner_db, admin, "hubpublic")
        ws = alice.get("/api/auth/me").json()["workspaces"][0]["id"]
        found = alice.get(f"/api/workspaces/{ws}/hub/browse", params={"q": PACKAGE, "source_id": src["id"]})
        pkgs = [p for p in found.json()["packages"] if p["name"] == PACKAGE]
        assert pkgs and pkgs[0]["latest"] and pkgs[0]["installed_version"] is None, found.text
        pkg = pkgs[0]

        r = alice.post(
            f"/api/workspaces/{ws}/hub/imports/from-index", json={"source_id": src["id"], "name": PACKAGE}
        )
        assert r.status_code == 201, r.text
        imp = wait_import(alice, r.json()["id"], ("ready", "failed"))
        assert imp["status"] == "ready", imp
        an = imp["analysis"]
        assert an["signature"]["status"] == "valid", an["signature"]
        assert an["package"]["name"] == PACKAGE and an["package"]["version"] == pkg["latest"]
        assert an["policy"]["allowed"] and all(i["status"] == "new" for i in an["items"]), an
        body: dict = {}
        if not an["signature"]["verified"]:  # a key this installation has not seen or trusted
            body["acknowledge_unverified"] = True
        r = alice.post(f"/api/hub/imports/{imp['id']}/apply", json=body)
        assert r.status_code == 202, r.text
        done = wait_import(alice, imp["id"], ("applied", "failed"))
        assert done["status"] == "applied", done

        installed = alice.get(f"/api/workspaces/{ws}/hub/installed").json()
        assert [(x["name"], x["version"]) for x in installed] == [(PACKAGE, pkg["latest"])]
        assert installed[0]["signer_fingerprint"] == an["signature"]["fingerprint"]
        if PACKAGE == "virelo-examples":
            agents = alice.get(f"/api/workspaces/{ws}/agents").json()
            assert any(a["slug"] == "plain-language-explainer" and a["config"]["tools"] == [] for a in agents)
            lib = alice.get(f"/api/workspaces/{ws}/hub/library").json()
            assert [x["name"] for x in lib] == ["Writing helpers"]
        again = alice.get(f"/api/workspaces/{ws}/hub/browse", params={"q": PACKAGE}).json()["packages"]
        assert any(p["installed_version"] == pkg["latest"] and not p["update_available"] for p in again)

        r = alice.delete(f"/api/hub/installed/{installed[0]['id']}", params={"remove_items": "true"})
        assert r.status_code == 200, r.text
        assert alice.get(f"/api/workspaces/{ws}/hub/installed").json() == []
        assert alice.get(f"/api/workspaces/{ws}/hub/library").json() == []
    finally:
        admin.delete(f"/api/admin/hub/sources/{src['id']}")
