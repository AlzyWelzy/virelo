# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fast, resumable Hugging Face model downloads.

Uses aria2c (many parallel connections per file) when available, which is several times faster than a
single stream on links with high latency to the Hugging Face CDN. Falls back to huggingface_hub.

Layout: <models_dir>/<org>/<name>/ holds a plain copy of the repository (no HF cache indirection), plus
`.virelo-model.json` describing what was downloaded. Only standard library is required, so the module can
run as `python -m virelo.inference.downloader` in a bare container.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://huggingface.co")


@dataclass
class RepoFile:
    path: str
    size: int


def aria2_proxy_args(env: Mapping[str, str]) -> list[str]:
    """aria2c ignores HTTPS_PROXY (it reads only lower-case names, and not all of them): pass the proxy the
    container is given (the egress proxy, the only way out of the api, worker and migrate) explicitly."""
    proxy = env.get("https_proxy") or env.get("HTTPS_PROXY") or env.get("all_proxy") or env.get("ALL_PROXY")
    if not proxy:
        return []
    args = [f"--all-proxy={proxy}"]
    if no_proxy := env.get("no_proxy") or env.get("NO_PROXY"):
        args.append(f"--no-proxy={no_proxy}")
    return args


def _request(url: str, token: str | None) -> urllib.request.Request:
    req = urllib.request.Request(url, headers={"User-Agent": "virelo-model-downloader"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    return req


def list_files(repo: str, revision: str, token: str | None) -> list[RepoFile]:
    url = f"{HF_ENDPOINT}/api/models/{repo}/tree/{urllib.parse.quote(revision)}?recursive=true"
    files: list[RepoFile] = []
    while url:
        with urllib.request.urlopen(_request(url, token), timeout=60) as resp:
            items = json.load(resp)
            link = resp.headers.get("Link", "")
        files += [RepoFile(i["path"], int(i.get("size", 0))) for i in items if i.get("type") == "file"]
        url = ""
        for part in link.split(","):
            if 'rel="next"' in part:
                url = part[part.find("<") + 1 : part.find(">")]
    return files


def select(files: list[RepoFile], include: list[str], exclude: list[str]) -> list[RepoFile]:
    out = []
    for f in files:
        if include and not any(fnmatch.fnmatch(f.path, p) for p in include):
            continue
        if any(fnmatch.fnmatch(f.path, p) for p in exclude):
            continue
        out.append(f)
    return out


def _done(target: Path, f: RepoFile) -> bool:
    p = target / f.path
    return p.exists() and p.stat().st_size == f.size and not (p.parent / (p.name + ".aria2")).exists()


def download(
    repo: str,
    models_dir: Path,
    *,
    revision: str = "main",
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    token: str | None = None,
    connections: int = 16,
    log=print,
) -> Path:
    include, exclude = include or [], exclude or []
    target = models_dir / repo
    target.mkdir(parents=True, exist_ok=True)
    files = select(list_files(repo, revision, token), include, exclude)
    if not files:
        raise SystemExit(f"no files matched in {repo}")
    total = sum(f.size for f in files)
    todo = [f for f in files if not _done(target, f)]
    log(f"{repo}: {len(files)} files, {total / 1e9:.1f} GB; {len(todo)} to fetch")

    if todo and shutil.which("aria2c"):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as lst:
            for f in todo:
                url = f"{HF_ENDPOINT}/{repo}/resolve/{urllib.parse.quote(revision)}/{urllib.parse.quote(f.path)}"
                lst.write(f"{url}\n  dir={target / Path(f.path).parent}\n  out={Path(f.path).name}\n")
            list_path = lst.name
        cmd = [
            "aria2c",
            "-i",
            list_path,
            "-c",
            "--auto-file-renaming=false",
            "--allow-overwrite=true",
            f"-x{connections}",
            f"-s{connections}",
            "-k8M",
            "-j2",
            "--file-allocation=none",
            "--retry-wait=5",
            "--max-tries=20",
            "--summary-interval=30",
            "--console-log-level=warn",
            *aria2_proxy_args(os.environ),
        ]
        env = dict(os.environ)
        if token:
            # aria2 reads the header from its config; pass via a private conf file, not argv.
            conf = Path(tempfile.mkstemp(suffix=".conf")[1])
            conf.write_text(f"header=Authorization: Bearer {token}\n")
            conf.chmod(0o600)
            cmd += [f"--conf-path={conf}"]
        start = time.time()
        try:
            subprocess.run(cmd, check=True, env=env)
        finally:
            os.unlink(list_path)
            if token:
                conf.unlink(missing_ok=True)
        log(f"{repo}: fetched in {time.time() - start:.0f}s")
    elif todo:
        from huggingface_hub import snapshot_download  # type: ignore

        snapshot_download(
            repo,
            revision=revision,
            local_dir=target,
            allow_patterns=include or None,
            ignore_patterns=exclude or None,
            token=token,
        )

    bad = [f.path for f in files if not _done(target, f)]
    if bad:
        raise SystemExit(f"{repo}: incomplete files: {bad[:5]}")
    (target / ".virelo-model.json").write_text(
        json.dumps(
            {
                "repo": repo,
                "revision": revision,
                "files": len(files),
                "bytes": total,
                "include": include,
                "exclude": exclude,
                "completed_at": time.time(),
            },
            indent=2,
        )
    )
    log(f"{repo}: complete at {target}")
    return target


def _token_from_env() -> str | None:
    if os.environ.get("HF_TOKEN"):
        return os.environ["HF_TOKEN"]
    p = Path(os.environ.get("VIRELO_SECRETS_DIR", "/run/virelo-secrets")) / "hf_token"
    try:
        return p.read_text().strip() or None
    except OSError:
        return None


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Download a Hugging Face model repository")
    ap.add_argument("repo")
    ap.add_argument("--models-dir", default=os.environ.get("VIRELO_MODELS_DIR", "/models"))
    ap.add_argument("--revision", default="main")
    ap.add_argument("--include", action="append", default=[])
    ap.add_argument("--exclude", action="append", default=[])
    ap.add_argument("--connections", type=int, default=16)
    a = ap.parse_args(argv)
    download(
        a.repo,
        Path(a.models_dir),
        revision=a.revision,
        include=a.include,
        exclude=a.exclude,
        token=_token_from_env(),
        connections=a.connections,
    )


if __name__ == "__main__":
    sys.exit(main())
