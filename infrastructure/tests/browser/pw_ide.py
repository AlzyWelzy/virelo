# SPDX-License-Identifier: AGPL-3.0-or-later
"""Browser check of the coding IDE: open, edit and save a file (Ctrl+S), run a command, see the change, commit,
history, the terminal, 390 px."""

import time

from common import BASE, D, check, context, no_overflow, seed, summary, watch
from playwright.sync_api import sync_playwright

MARK = "# edited in the browser check"
URL = f"{BASE}/w/{seed['ws']}/code/{seed['pid']}"
with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox"])
    c = context(b, 1440, 900)
    page = c.new_page()
    watch(page)
    api = lambda path: page.request.get(f"{BASE}/api{path}").json()

    def open_ide():
        page.goto(URL, wait_until="load")
        page.wait_for_selector("ul[aria-label='Project files']", timeout=60000)
        return "file tree shown"

    check("open the IDE", open_ide)

    def open_file():
        tree = page.locator("ul[aria-label='Project files']")
        tree.get_by_role("button", name="app", exact=True).click()
        tree.locator("button[title='app/__init__.py']").click()
        page.wait_for_selector(".monaco-editor .view-lines", timeout=30000)
        page.wait_for_function(
            "document.querySelector('.monaco-editor .view-lines').textContent.replace(/\u00a0/g, ' ').includes('def greet')",
            timeout=30000,
        )
        return "app/__init__.py open in the editor"

    check("open a file", open_file)

    def edit_save():
        page.locator(".monaco-editor .view-lines").click()
        page.keyboard.press("Control+End")
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        page.keyboard.type(MARK)
        page.wait_for_selector("[role=tablist][aria-label='Open files'] [aria-label=unsaved]", timeout=10000)
        page.keyboard.press("Control+s")
        page.wait_for_selector(
            "[role=tablist][aria-label='Open files'] [aria-label=unsaved]", state="detached", timeout=20000
        )
        f = api(f"/code/projects/{seed['pid']}/file?path=app/__init__.py")
        assert MARK in f["content"], f["content"][-300:]
        page.screenshot(path=f"{D}/ide-edit.png")
        return "unsaved dot shown, Ctrl+S saved it, the API returns the new line"

    check("edit and save with Ctrl+S", edit_save)

    def run_cmd():
        page.get_by_role("tab", name="Run").click()
        page.fill("#run-cmd", "tail -n 1 app/__init__.py && python3 -c 'print(6*7)'")
        page.keyboard.press("Enter")
        page.wait_for_selector("text=/exit 0/", timeout=120000)
        out = page.locator("pre").all_inner_texts()
        assert any(MARK in t for t in out) and any("42" in t for t in out), out
        return "command ran in the sandbox: exit 0, output has the saved line and 42"

    check("run a command", run_cmd)

    def changes_commit():
        page.get_by_role("tab", name="Changes (1)").click()
        lst = page.locator("ul[aria-label='Changed files']")
        lst.get_by_text("app/__init__.py").click()
        page.wait_for_selector("[role=tab]:has-text('Δ __init__.py')", timeout=15000)
        page.fill("#commit-msg", "Edit from the browser check")
        page.get_by_role("button", name="Commit all changes").click()
        page.wait_for_selector("text=No uncommitted changes.", timeout=30000)
        log = page.request.get(f"{BASE}/api/code/projects/{seed['pid']}/git/log").json()
        msgs = [
            e.get("message") or e.get("subject")
            for e in (log.get("commits") if isinstance(log, dict) else log)
        ]
        assert any("Edit from the browser check" in (m or "") for m in msgs), msgs[:3]
        return "the change listed, its diff opened, committed; git log has the commit"

    check("see changes, diff and commit", changes_commit)

    def history():
        page.get_by_role("tab", name="History").click()
        page.wait_for_selector("text=Edit from the browser check", timeout=20000)
        return "History panel shows the commit"

    check("history panel", history)

    def terminal():
        page.get_by_role("tab", name="Terminal").click()
        page.wait_for_selector(".xterm", timeout=30000)
        time.sleep(3)
        page.locator(".xterm").click()
        page.keyboard.type("echo TERM-$((6*7))")
        page.keyboard.press("Enter")
        page.wait_for_function(
            "document.querySelector('.xterm-rows') && document.querySelector('.xterm-rows').innerText.includes('TERM-42')",
            timeout=30000,
        )
        page.screenshot(path=f"{D}/ide-terminal.png")
        return "typed into the terminal; output TERM-42"

    check("terminal", terminal)

    def mobile():
        m = context(b, 390, 844, mobile=True)
        pg = m.new_page()
        watch(pg)
        pg.goto(URL, wait_until="load")
        pg.wait_for_selector("ul[aria-label='Project files']", timeout=60000)
        r = no_overflow(pg)
        pg.screenshot(path=f"{D}/ide-390.png")
        m.close()
        return r

    check("390 px", mobile)
    summary()
