# SPDX-License-Identifier: AGPL-3.0-or-later
"""Type a line and press Ctrl+S straight away, five times: every save must hold what the editor shows."""

import time

from common import BASE, check, context, seed, summary, watch
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox"])
    c = context(b, 1440, 900)
    page = c.new_page()
    watch(page)
    page.goto(f"{BASE}/w/{seed['ws']}/code/{seed['pid']}", wait_until="load")
    page.wait_for_selector("ul[aria-label='Project files']", timeout=60000)
    page.locator("ul[aria-label='Project files']").locator(
        "button[title='tests/test_app.py'], button:has-text('tests')"
    ).first.click()
    page.locator("button[title='tests/test_app.py']").click()
    page.wait_for_function(
        "document.querySelector('.monaco-editor .view-lines')?.textContent.includes('import')", timeout=30000
    )
    for i in range(1, 6):

        def one(i=i):
            page.locator(".monaco-editor .view-lines").click()
            page.keyboard.press("Control+End")
            page.keyboard.press("Enter")
            page.keyboard.type(f"# quick save {i}")
            page.keyboard.press("Control+s")
            time.sleep(3)
            content = page.request.get(
                f"{BASE}/api/code/projects/{seed['pid']}/file?path=tests/test_app.py"
            ).json()["content"]
            dirty = page.locator("[role=tablist][aria-label='Open files'] [aria-label=unsaved]").count()
            assert content.rstrip().endswith(f"# quick save {i}") and dirty == 0, (
                f"saved tail {content[-40:]!r}, unsaved dot {dirty}"
            )
            return "saved what the editor shows; no unsaved dot"

        check(f"type then Ctrl+S at once ({i})", one)
    summary()
