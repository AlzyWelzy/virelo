# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared setup for the browser checks: a signed-in context against Traefik inside the stack."""

import json
import os
import re
from urllib.parse import urlsplit

D = "/pw"
with open(f"{D}/seed.json") as f:
    seed = json.load(f)
BASE, PUBLIC = "http://traefik:8000", os.environ["PUBLIC_URL"]
results, problems = [], []


def check(name, fn):
    try:
        r = fn()
        results.append((name, True))
        print(f"PASS  {name}: {r or ''}", flush=True)
    except Exception as e:
        results.append((name, False))
        print(f"FAIL  {name}: {str(e)[:600]}", flush=True)


def context(b, w, h, mobile=False):
    c = b.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
    c.add_cookies(
        [
            {
                "name": "virelo_session",
                "value": seed["cookie"],
                "domain": "traefik",
                "path": "/",
                "secure": False,
                "httpOnly": True,
                "sameSite": "Lax",
            }
        ]
    )
    c.route(re.compile(r".*/api/.*"), lambda r: r.continue_(headers={**r.request.headers, "origin": PUBLIC}))
    return c


def watch(page):
    page.on("console", lambda m: m.type == "error" and problems.append(f"console: {m.text[:300]}"))
    page.on("pageerror", lambda e: problems.append(f"pageerror: {str(e)[:300]}"))
    page.on("dialog", lambda d: (problems.append(f"native dialog: {d.message}"), d.dismiss()))
    page.on(
        "response",
        lambda r: (
            "/api/" in r.url
            and r.status >= 400
            and problems.append(f"HTTP {r.status} {r.request.method} {urlsplit(r.url).path}")
        ),
    )


def no_overflow(page):
    w = page.evaluate("document.documentElement.scrollWidth")
    vw = page.evaluate("window.innerWidth")
    assert w <= vw + 1, f"horizontal overflow: {w} > {vw}"
    return f"scrollWidth {w} <= {vw}"


def summary():
    ok = sum(1 for _, p in results if p)
    print(f"{ok}/{len(results)} checks passed")
    print("PROBLEMS: " + ("none" if not problems else "\n  " + "\n  ".join(dict.fromkeys(problems))))
