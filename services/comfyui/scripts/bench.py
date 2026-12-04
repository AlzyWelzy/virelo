# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run one workflow template through virelo.media.comfy against a live ComfyUI and report timings.

Runs inside the backend image (it needs httpx and the virelo package):

    python bench.py --url http://comfyui:8188 --workflow flux_schnell_t2i \
        --param prompt="a lighthouse at dusk" --param seed=1 --runs 2 --out /out
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys

from virelo.media.comfy import ComfyClient


def parse_value(raw: str):
    try:
        return json.loads(raw)
    except ValueError:
        return raw


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--workflows-dir", type=pathlib.Path, default=None)
    ap.add_argument("--workflow", required=True)
    ap.add_argument("--param", action="append", default=[], help="name=value (JSON or string)")
    ap.add_argument("--image", type=pathlib.Path, help="file for the template's image parameter")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--out", type=pathlib.Path, default=pathlib.Path("."))
    a = ap.parse_args()

    params = {}
    for p in a.param:
        k, _, v = p.partition("=")
        params[k] = parse_value(v)
    if a.image:
        params["image"] = a.image.read_bytes()
    a.out.mkdir(parents=True, exist_ok=True)
    async with ComfyClient(a.url, workflows_dir=a.workflows_dir, job_timeout=3600) as c:
        for i in range(a.runs):
            run_params = dict(params)
            if isinstance(params.get("seed"), int):
                run_params["seed"] = params["seed"] + i  # a new seed per run, or ComfyUI serves its cache
            r = await c.run(a.workflow, run_params)
            files = []
            for o in r.outputs:
                dest = a.out / f"{a.workflow}-run{i + 1}-{pathlib.Path(o.filename).name}"
                dest.write_bytes(o.data)
                files.append({"file": dest.name, "bytes": len(o.data), "content_type": o.content_type})
            print(
                json.dumps(
                    {
                        "workflow": r.workflow,
                        "run": i + 1,
                        "seed": r.seed,
                        "params": r.params,
                        "models": r.models,
                        "timings": r.timings,
                        "outputs": files,
                    }
                ),
                flush=True,
            )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
