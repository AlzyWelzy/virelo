# SPDX-License-Identifier: AGPL-3.0-or-later
"""Browser check of the video editor, edited by hand: add two clips and music, trim, crossfade, reorder, a text
overlay, save, reload, render a draft, 390 px."""

import re

from common import BASE, D, check, context, no_overflow, seed, summary, watch
from playwright.sync_api import sync_playwright

URL = f"{BASE}/w/{seed['ws']}/studio/video/{seed['vid']}"
TEXT = "Hello from the browser check"
with sync_playwright() as p:
    b = p.chromium.launch(args=["--no-sandbox"])
    c = context(b, 1440, 1000)
    page = c.new_page()
    watch(page)
    track = lambda: page.locator("ol[aria-label='Video track']")
    clips = lambda: [
        t
        for t in track()
        .locator("button[aria-label^='Clip ']")
        .evaluate_all("els => els.map(e => e.getAttribute('aria-label'))")
    ]

    def open_editor():
        page.goto(URL, wait_until="load")
        page.wait_for_selector("text=The timeline is empty", timeout=60000)
        return "empty timeline"

    check("open the editor", open_editor)

    def pick(button, name):
        page.locator("section[aria-labelledby='tracks-title']").get_by_role(
            "button", name=button, exact=True
        ).click()
        dlg = page.get_by_role("dialog")
        dlg.get_by_role("button").filter(has_text=name).first.click(timeout=30000)
        dlg.wait_for(state="detached", timeout=10000)

    def add_clips():
        pick("Clip", "red-clip.mp4")
        track().wait_for(timeout=15000)
        pick("Clip", "blue-clip.mp4")
        page.wait_for_function(
            "[...document.querySelectorAll(\"ol[aria-label='Video track'] button[aria-label^='Clip ']\")].filter(e => /(red|blue)-clip\\.mp4, 4\\.0 seconds/.test(e.getAttribute('aria-label'))).length === 2",
            timeout=20000,
        )
        cl = clips()
        assert "red-clip.mp4, 4.0 seconds" in cl[0] and "blue-clip.mp4, 4.0 seconds" in cl[1], cl
        return "; ".join(cl)

    check("add two clips from Files", add_clips)

    def trim_crossfade():
        track().locator("button[aria-label^='Clip 2 of 2']").click()
        page.get_by_label("In point (s)", exact=True).fill("1")
        page.get_by_label("In point (s)", exact=True).press("Tab")
        page.get_by_label("Transition in", exact=True).select_option("crossfade")
        page.wait_for_function(
            "[...document.querySelectorAll(\"ol[aria-label='Video track'] button[aria-label^='Clip 2']\")].some(e => /3\\.0 seconds, crossfade in/.test(e.getAttribute('aria-label')))",
            timeout=10000,
        )
        return clips()[1]

    check("trim clip 2 and crossfade into it", trim_crossfade)

    def reorder():
        track().locator("button[aria-label^='Clip 1 of 2']").click()
        page.get_by_role("button", name="Move clip later").click()
        cl = clips()
        assert "red-clip.mp4" in cl[1] and "blue-clip.mp4" in cl[0], cl
        page.get_by_role("button", name="Move clip earlier").click()
        cl = clips()
        assert "red-clip.mp4" in cl[0], cl
        return "moved later and back"

    check("reorder clips", reorder)

    def music_and_text():
        pick("Audio", "music.wav")
        page.get_by_label("Role", exact=True).select_option("music")
        page.locator("section[aria-labelledby='tracks-title']").get_by_role(
            "button", name="Text", exact=True
        ).click()
        page.get_by_label("Text", exact=True).fill(TEXT)
        return "music track and a text overlay added"

    check("music and a text overlay", music_and_text)

    def save_reload():
        page.get_by_role("button", name="Save", exact=True).click()
        page.wait_for_function(
            "[...document.querySelectorAll('button')].some(b => b.textContent.trim() === 'Save' && b.disabled)",
            timeout=20000,
        )
        pr = page.request.get(f"{BASE}/api/video-projects/{seed['vid']}").json()
        tl = pr["timeline"]
        assert (
            len(tl["clips"]) == 2
            and tl["clips"][1]["in_s"] == 1
            and tl["clips"][1]["transition"]["type"] == "crossfade"
        ), tl["clips"]
        assert tl["audio"][0]["role"] == "music" and tl["overlays"][0]["text"] == TEXT, (
            tl["audio"],
            tl["overlays"],
        )
        page.reload(wait_until="load")
        page.wait_for_function(
            "[...document.querySelectorAll(\"ol[aria-label='Video track'] button[aria-label^='Clip ']\")].map(e => e.getAttribute('aria-label')).join('|').match(/red-clip\\.mp4, 4\\.0 seconds.*blue-clip\\.mp4, 3\\.0 seconds, crossfade in/)",
            timeout=30000,
        )
        page.screenshot(path=f"{D}/video-edit.png", full_page=True)
        return (
            "saved (API has trim, crossfade, music, text) and the timeline is back after reload: "
            + "; ".join(clips())
        )

    check("save and reload", save_reload)

    def render():
        page.locator("#render-quality").select_option("draft")
        page.get_by_role("button", name=re.compile(r"^Render")).click()
        page.wait_for_selector(".badge-success:has-text('succeeded'), .badge-danger", timeout=600000)
        assert page.locator(".badge-danger").count() == 0, page.locator("[role=alert]").all_inner_texts()
        page.wait_for_selector("video[src]", timeout=30000)
        page.screenshot(path=f"{D}/video-render.png", full_page=True)
        return "draft render succeeded and plays in the page"

    check("render a draft", render)

    def mobile():
        m = context(b, 390, 844, mobile=True)
        pg = m.new_page()
        watch(pg)
        pg.goto(URL, wait_until="load")
        pg.wait_for_selector("ol[aria-label='Video track']", timeout=60000)
        r = no_overflow(pg)
        pg.screenshot(path=f"{D}/video-390.png")
        m.close()
        return r

    check("390 px", mobile)
    summary()
