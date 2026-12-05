# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release ComfyUI's cached models after it has been idle for a while.

ComfyUI keeps the models of recent jobs in system RAM (about 20 GB after a video job), and keeps them for as long
as it runs. On a shared server that memory is better given back: after COMFYUI_IDLE_FREE_MINUTES (default 15) with
no job, this asks ComfyUI to unload its models and clear its cache (POST /free, the same call Virelo makes before a
voice job). The next job reloads them from disk: on an L4 the first FLUX.1-schnell image after a release takes
about 22 s instead of about 8 s. 0 switches this off.

Activity is the newer of: the last time a job was seen running or queued, and the newest file in ComfyUI's input,
output and temp directories (short jobs can start and finish between two polls). /free never interrupts a job:
ComfyUI applies it between jobs.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8188"
DIRS = ("/data/input", "/data/output", "/data/temp")
POLL_S = 60


def should_free(now: float, last_activity: float, last_free: float, idle_s: float, busy: bool) -> bool:
    """Free once per idle period: idle long enough, and something happened since the last release."""
    return idle_s > 0 and not busy and last_activity > last_free and now - last_activity >= idle_s


def newest_mtime(dirs: tuple[str, ...] = DIRS) -> float:
    newest = 0.0
    for d in dirs:
        for root, _, files in os.walk(d):
            for name in files:
                try:
                    newest = max(newest, os.stat(os.path.join(root, name)).st_mtime)
                except OSError:  # removed by the retention sweep meanwhile
                    pass
    return newest


def busy() -> bool:
    with urllib.request.urlopen(f"{BASE}/queue", timeout=10) as r:
        q = json.load(r)
    return bool(q.get("queue_running") or q.get("queue_pending"))


def free() -> None:
    body = json.dumps({"unload_models": True, "free_memory": True}).encode()
    req = urllib.request.Request(f"{BASE}/free", data=body, headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=10).close()


def main() -> None:
    try:
        idle_s = float(os.environ.get("COMFYUI_IDLE_FREE_MINUTES", "15")) * 60
    except ValueError:
        idle_s = 15 * 60
    if idle_s <= 0:
        return
    last_free = last_busy = time.time()  # nothing is loaded at start
    while True:
        time.sleep(POLL_S)
        try:
            is_busy = busy()
            now = time.time()
            if is_busy:
                last_busy = now
            last_activity = max(last_busy, newest_mtime())
            if should_free(now, last_activity, last_free, idle_s, is_busy):
                free()
                last_free = time.time()
                print(
                    f"idle_free: released cached models after {idle_s / 60:g} idle minutes", file=sys.stderr
                )
        except Exception as e:  # ComfyUI starting or restarting: try again next poll
            print(f"idle_free: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
