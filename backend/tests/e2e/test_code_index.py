# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end test of the code index (docs/CODEBASE_INTELLIGENCE.md) against a running stack: the helper in a
real gVisor sandbox, the API endpoints, and semantic search with the embedding and reranking services.

Run with:  infrastructure/tests/e2e.sh tests/e2e/test_code_index.py
A larger, timed run on a real repository (cloned through the sandbox's egress; needs network for projects):
           VIRELO_E2E_INDEX_REPO=https://github.com/... infrastructure/tests/e2e.sh tests/e2e/test_code_index.py
"""

from __future__ import annotations

import os
import time

import pytest

from tests.e2e.test_coding import setup, wait_job  # noqa: F401  (fixture: alice's ready Python project, bob, viewer carol)
from tests.e2e.test_m1_flow import owner_db, reset_rate_limits  # noqa: F401  (fixtures)

FILES = {
    "shop/__init__.py": "",
    "shop/pricing.py": (
        "def apply_discount(total, percent):\n"
        '    """Reduce a price by a percentage."""\n'
        "    return round(total * (1 - percent / 100), 2)\n\n\n"
        "def with_vat(total, rate=0.2):\n"
        "    return round(total * (1 + rate), 2)\n"
    ),
    "shop/auth.py": (
        "import hashlib\nimport os\n\n\n"
        "def hash_password(password: str) -> str:\n"
        "    salt = os.urandom(16)\n"
        '    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)\n'
        "    return salt.hex() + digest.hex()\n"
    ),
    "shop/cart.py": (
        "from shop.pricing import apply_discount\n\n\n"
        "class Cart:\n"
        "    def __init__(self):\n"
        "        self.items = []\n\n"
        "    def total(self, discount=0):\n"
        "        return apply_discount(sum(self.items), discount)\n"
    ),
    "tests/test_cart.py": "from shop.cart import Cart\n\n\ndef test_total():\n    assert Cart().total() == 0\n",
    "docs/setup.md": "# Setup\n\n## Running the tests\n\nUse pytest.\n",
    ".env": "SECRET_TOKEN=do-not-index\n",
}


def test_code_index(setup):  # noqa: F811
    alice, carol, bob, pid = setup["alice"], setup["carol"], setup["bob"], setup["pid"]
    for path, content in FILES.items():
        r = alice.put(f"/api/code/projects/{pid}/file", json={"path": path, "content": content})
        assert r.status_code == 200, r.text
    base = f"/api/code/projects/{pid}/index"

    st = alice.post(base).json()
    assert st["index"]["complete"] and st["languages"]["python"] >= 6, st
    assert "markdown" in st["languages"]

    d = alice.get(f"{base}/symbol", params={"name": "apply_discount"}).json()["definitions"]
    assert [(x["path"], x["line"], x["kind"]) for x in d] == [("shop/pricing.py", 1, "function")]
    refs = alice.get(f"{base}/references", params={"name": "apply_discount"}).json()
    assert {(r["path"], r["line"]) for r in refs["references"]} == {("shop/cart.py", 1), ("shop/cart.py", 9)}
    deps = alice.get(f"{base}/dependencies", params={"path": "shop/cart.py"}).json()
    assert deps["imports"][0]["files"] == ["shop/pricing.py"]
    assert [x["path"] for x in deps["imported_by"]] == ["tests/test_cart.py"]
    tests = alice.get(f"{base}/tests", params={"path": "shop/pricing.py"}).json()["tests"]
    assert [t["path"] for t in tests] == ["tests/test_cart.py"]
    aff = alice.post(f"{base}/affected", json={"paths": ["shop/pricing.py"]}).json()
    assert {a["path"] for a in aff["affected"]} == {"shop/cart.py", "tests/test_cart.py"}
    m = alice.get(f"{base}/map", params={"max_chars": 4000}).json()
    assert "class Cart:" in m["map"] and "def apply_discount(total, percent):" in m["map"]
    arch = alice.get(f"{base}/architecture").json()
    assert {"shop", "tests"} <= {a["path"] for a in arch["areas"]}
    assert alice.get(f"{base}/search", params={"q": "with vat"}).json()["results"][0]["name"] == "with_vat"
    # The .env file is never indexed; nothing outside the project can be named.
    assert alice.get(f"{base}/dependencies", params={"path": ".env"}).status_code == 404
    assert alice.get(f"{base}/dependencies", params={"path": "../etc/passwd"}).status_code == 400

    # Semantic search: the right function without sharing its words, after embedding the project.
    t0 = time.time()
    sem = alice.get(f"{base}/semantic", params={"q": "store user credentials securely", "limit": 3}).json()
    assert sem["semantic"] and sem["index"]["complete"], sem
    assert sem["results"][0]["path"] == "shop/auth.py" and sem["results"][0]["name"] == "hash_password", sem
    assert "pbkdf2_hmac" in sem["results"][0]["snippet"]
    first = time.time() - t0
    sem2 = alice.get(f"{base}/semantic", params={"q": "lower the price by some percent", "limit": 3}).json()
    assert sem2["index"]["embedded_now"] == 0  # nothing changed: nothing embedded again
    assert sem2["results"][0]["name"] == "apply_discount", sem2
    print(f"semantic search: first call {first:.1f}s (with embedding), second {sem2}")

    # A changed file is embedded again; a deleted one disappears.
    alice.put(
        f"/api/code/projects/{pid}/file",
        json={"path": "shop/pricing.py", "content": FILES["shop/pricing.py"] + "\n\ndef free_shipping(total):\n"
              "    return total >= 50\n"},
    )  # fmt: skip
    assert alice.delete(f"/api/code/projects/{pid}/file", params={"path": "shop/auth.py"}).status_code == 200
    sem3 = alice.get(f"{base}/semantic", params={"q": "is delivery free for this order", "limit": 3}).json()
    assert sem3["index"]["embedded_now"] >= 1
    assert sem3["results"][0]["name"] == "free_shipping", sem3
    sem4 = alice.get(f"{base}/semantic", params={"q": "hash a password", "limit": 5}).json()
    assert "shop/auth.py" not in {r["path"] for r in sem4["results"]}

    # Viewers can use the index; other workspaces cannot see the project.
    assert carol.get(f"{base}/symbol", params={"name": "Cart"}).status_code == 200
    assert carol.get(f"{base}/semantic", params={"q": "cart total"}).status_code == 200
    assert bob.get(f"{base}/symbol", params={"name": "Cart"}).status_code == 404
    assert bob.get(f"{base}/semantic", params={"q": "cart total"}).status_code == 404


@pytest.mark.skipif(
    not os.environ.get("VIRELO_E2E_INDEX_REPO"), reason="set VIRELO_E2E_INDEX_REPO to a repository URL"
)
def test_code_index_real_repository(setup):  # noqa: F811
    """Index and embed a whole real repository through the API, and print how long each step took."""
    alice, ws = setup["alice"], setup["ws"]
    url = os.environ["VIRELO_E2E_INDEX_REPO"]
    t0 = time.time()
    r = alice.post(
        f"/api/workspaces/{ws}/code/projects", json={"name": "big", "source": {"type": "git", "url": url}}
    )
    assert r.status_code == 201, r.text
    job = wait_job(alice, r.json()["job"]["id"])
    assert job["status"] == "succeeded", job
    pid = r.json()["id"]
    base = f"/api/code/projects/{pid}/index"
    clone_s = time.time() - t0

    t0 = time.time()
    st = alice.post(base).json()
    while not st["index"]["complete"]:
        st = alice.post(base).json()
    index_s = time.time() - t0
    t0 = time.time()
    again = alice.post(base).json()
    noop_s = time.time() - t0
    assert again["index"]["parsed"] == 0, again
    t0 = time.time()
    m = alice.get(f"{base}/map", params={"max_chars": 8000}).json()
    map_s = time.time() - t0
    assert m["map"], m

    t0 = time.time()
    rounds, embedded = 0, 0
    while True:
        rounds += 1
        r = alice.post(f"{base}/semantic")
        assert r.status_code == 200, (r.status_code, r.text)
        sync = r.json()
        embedded += sync["embedded_now"]
        if sync["complete"] or rounds > 60:
            break
    embed_s = time.time() - t0
    assert sync["complete"], sync
    t0 = time.time()
    sem = alice.get(
        f"{base}/semantic", params={"q": "where are passwords checked at login", "limit": 5}
    ).json()
    search_s = time.time() - t0
    assert sem["semantic"] and sem["results"], sem
    print(
        f"\nrepository {url}: {st['index']['files']} files, {st['symbols']} symbols, "
        f"{st['resolved_imports']} resolved imports, languages {st['languages']}\n"
        f"clone {clone_s:.1f}s; index {index_s:.1f}s; up-to-date check {noop_s:.2f}s; map {map_s:.2f}s; "
        f"embedding {embedded} chunks in {embed_s:.1f}s over {rounds} calls; semantic search {search_s:.2f}s\n"
        f"top results: {[(x['path'], x.get('name')) for x in sem['results']]}"
    )
