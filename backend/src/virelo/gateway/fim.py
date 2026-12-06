# SPDX-License-Identifier: AGPL-3.0-or-later
"""Inline autocomplete (fill-in-the-middle): POST /v1/ide/completions.

Request (JSON):
  model        alias to use; default "virelo-autocomplete"
  prefix       text before the cursor (required)
  suffix       text after the cursor (default "")
  path         the file's path in the project, shown to the model (optional)
  language     the editor's language id (optional, informational)
  context      up to MAX_CONTEXT_FILES other files [{path, text}] the editor thinks are relevant (optional)
  max_tokens   default 64, at most 512
  temperature  default 0.0
  stop         extra stop strings (optional)
  max_lines    cut the completion after this many lines (optional; 1 = single-line completion)

Response: {id, object: "ide.completion", model, completion, finish_reason, usage: {prompt_tokens,
completion_tokens}}. `completion` is the text to insert at the cursor; it may be empty.

The request runs at priority P0 (scheduler.py) on the `coder` upstream, a vLLM server with a base code model
trained for fill-in-the-middle. Each model family spells the prompt differently: the gateway recognises the
family from the model the upstream serves (detect_format), or the alias's defaults name it as `fim` (a key of
TEMPLATES) for a model it does not recognise. It builds the prompt and calls the upstream's /completions.
Closing the connection (the editor does when the user keeps typing) cancels the generation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import Request
from fastapi.responses import Response

DEFAULT_ALIAS = "virelo-autocomplete"
MAX_PREFIX_CHARS = 12_000
MAX_SUFFIX_CHARS = 4_000
MAX_CONTEXT_FILES = 8
MAX_CONTEXT_CHARS = 16_000
MAX_TOKENS = 512


@dataclass(frozen=True)
class Template:
    prefix: str
    suffix: str
    middle: str
    file_sep: str = ""  # repository-level format: other files first, each introduced by file_sep + path
    # Markers that end a completion, most important first. The end-of-text token stops generation by itself.
    # vLLM accepts at most four stop strings per request, so only the first ones are sent (see to_completions).
    stop: tuple[str, ...] = ()
    order: str = "psm"  # psm: prefix, suffix, middle; spm: suffix first (the order the model was trained on)


TEMPLATES: dict[str, Template] = {
    # Qwen2.5-Coder base models (Apache-2.0 for 0.5B, 1.5B, 7B, 14B, 32B; 3B is research-only)
    "qwen2.5-coder": Template(
        "<|fim_prefix|>",
        "<|fim_suffix|>",
        "<|fim_middle|>",
        "<|file_sep|>",
        ("<|file_sep|>", "<|fim_pad|>", "<|repo_name|>", "<|fim_prefix|>"),
    ),
    # StarCoder2 (BigCode OpenRAIL-M)
    "starcoder2": Template(
        "<fim_prefix>",
        "<fim_suffix>",
        "<fim_middle>",
        "<file_sep>",
        ("<file_sep>", "<fim_prefix>", "<fim_suffix>", "<fim_middle>"),
    ),
    # JetBrains Mellum (Apache-2.0), trained suffix-first with <filename> separators
    "mellum": Template(
        "<fim_prefix>",
        "<fim_suffix>",
        "<fim_middle>",
        "<filename>",
        ("<filename>", "<fim_prefix>", "<fim_suffix>", "<fim_middle>"),
        "spm",
    ),
    # IBM Granite Code base models (Apache-2.0), StarCoder-style markers with <filename> separators
    "granite-code": Template(
        "<fim_prefix>",
        "<fim_suffix>",
        "<fim_middle>",
        "<filename>",
        ("<filename>", "<fim_pad>", "<fim_prefix>", "<fim_suffix>"),
    ),
    # DeepSeek-Coder base models
    "deepseek-coder": Template(
        "<｜fim▁begin｜>",
        "<｜fim▁hole｜>",
        "<｜fim▁end｜>",
        "",
        ("<｜fim▁begin｜>", "<｜fim▁hole｜>", "<｜fim▁end｜>", "<|EOT|>"),
    ),
}


# Model directory or repository name fragments (lower case) -> format, for detect_format.
FAMILY_HINTS: tuple[tuple[str, str], ...] = (
    ("qwen2.5-coder", "qwen2.5-coder"),
    ("mellum", "mellum"),
    ("granite-", "granite-code"),
    ("starcoder2", "starcoder2"),
    ("deepseek-coder", "deepseek-coder"),
)


def detect_format(model: str | None) -> str | None:
    """The FIM format of a served model, from its path or repository name; None when not recognised."""
    name = (model or "").lower()
    return next((fmt for hint, fmt in FAMILY_HINTS if hint in name), None)


class FIMError(ValueError):
    pass


MAX_STOP = 4  # vLLM's limit on stop strings per request
# Every marker of every format: a completion is cut at the first one, whichever stop strings were sent.
_MARKERS = tuple(
    dict.fromkeys(m for t in TEMPLATES.values() for m in (t.prefix, t.suffix, t.middle, *t.stop))
)


def _clip_prefix(text: str, limit: int) -> str:
    """Keep the end of the prefix, starting at a line boundary when one is near."""
    if len(text) <= limit:
        return text
    cut = text[-limit:]
    nl = cut.find("\n")
    return cut[nl + 1 :] if 0 <= nl < 200 else cut


def _clip_suffix(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    nl = cut.rfind("\n")
    return cut[: nl + 1] if nl >= limit - 200 else cut


def build_prompt(
    t: Template, prefix: str, suffix: str, path: str = "", context: list[dict[str, Any]] | None = None
) -> str:
    """The prompt for one completion: optional context files, then prefix, suffix and the middle marker, in the
    order the model family was trained on."""
    parts: list[str] = []
    if t.file_sep and (context or path):
        budget = MAX_CONTEXT_CHARS
        for f in (context or [])[:MAX_CONTEXT_FILES]:
            text = str(f.get("text") or "")[:budget]
            if not text:
                continue
            parts.append(f"{t.file_sep}{f.get('path') or 'file'}\n{text}\n")
            budget -= len(text)
            if budget <= 0:
                break
        if path:
            parts.append(f"{t.file_sep}{path}\n")
    if t.order == "spm":
        parts.append(f"{t.suffix}{suffix}{t.prefix}{prefix}{t.middle}")
    else:
        parts.append(f"{t.prefix}{prefix}{t.suffix}{suffix}{t.middle}")
    return "".join(parts)


def tidy(completion: str, suffix: str, max_lines: int | None) -> str:
    """Make the raw generation safe to insert: cut at max_lines, and drop a tail that repeats the start of
    the text after the cursor (models often re-type the closing bracket or line that already follows)."""
    out = completion
    cut = min((i for i in (out.find(m) for m in _MARKERS) if i >= 0), default=-1)
    if cut >= 0:
        out = out[:cut]
    if max_lines and max_lines > 0:
        lines = out.split("\n")
        if len(lines) > max_lines:
            out = "\n".join(lines[:max_lines])
    head = suffix.lstrip(" \t")
    if head:
        first = head.split("\n", 1)[0]
        stripped = out.rstrip()
        if first.strip() and stripped.endswith(first.strip()):
            out = stripped[: len(stripped) - len(first.strip())].rstrip(" \t")
    return out


def to_completions(body: dict[str, Any], defaults: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Turn an /v1/ide/completions body into the upstream /completions body."""
    family = defaults.get("fim") or detect_format(defaults.get("_served_root"))
    if not family:
        raise FIMError(
            "The autocomplete model's prompt format is not known: an administrator sets it as the alias's 'fim' "
            f"default ({', '.join(TEMPLATES)})."
        )
    t = TEMPLATES.get(str(family))
    if t is None:
        raise FIMError(f"The autocomplete model's prompt format '{family}' is not known.")
    prefix = body.get("prefix")
    suffix = body.get("suffix", "")
    if not isinstance(prefix, str) or not isinstance(suffix, str):
        raise FIMError("Send 'prefix' (and optionally 'suffix') as text.")
    context = body.get("context") or []
    if not isinstance(context, list) or not all(isinstance(c, dict) for c in context):
        raise FIMError("'context' must be a list of {path, text} objects.")
    path = body.get("path") or ""
    if not isinstance(path, str):
        raise FIMError("'path' must be text.")
    try:
        max_tokens = min(MAX_TOKENS, max(1, int(body.get("max_tokens") or 64)))
        temperature = float(body.get("temperature") or 0.0)
    except (TypeError, ValueError):
        raise FIMError("'max_tokens' and 'temperature' must be numbers.") from None
    extra = body.get("stop") or []
    if isinstance(extra, str):
        extra = [extra]
    if not isinstance(extra, list) or not all(isinstance(s, str) for s in extra):
        raise FIMError("'stop' must be a string or a list of strings.")
    extra = [x for x in extra if x][:8]
    max_lines = body.get("max_lines")
    if max_lines == 1 and "\n" not in extra:
        extra.insert(0, "\n")  # single-line completion: stop at the end of the line instead of max_tokens
    # The caller's stop strings first (at most two), then the format's markers, up to vLLM's limit of four.
    stop = list(dict.fromkeys([*extra[:2], *t.stop]))[:MAX_STOP]
    prompt = build_prompt(
        t, _clip_prefix(prefix, MAX_PREFIX_CHARS), _clip_suffix(suffix, MAX_SUFFIX_CHARS), path, context
    )
    return {
        "model": body["model"],
        "prompt": prompt,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stop": stop,
        # Keep special tokens in the text, so that the format's markers can match as stop strings.
        "skip_special_tokens": False,
        "stream": False,
    }, "/completions"


def from_completions(
    data: dict[str, Any], request_body: dict[str, Any], trace: str, alias: str
) -> dict[str, Any]:
    choice = (data.get("choices") or [{}])[0]
    usage = data.get("usage") or {}
    max_lines = request_body.get("max_lines")
    return {
        "id": trace,
        "object": "ide.completion",
        "model": alias,
        "completion": tidy(
            str(choice.get("text") or ""),
            str(request_body.get("suffix") or ""),
            max_lines if isinstance(max_lines, int) else None,
        ),
        "finish_reason": choice.get("finish_reason"),
        "usage": {
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
        },
    }


async def handle(request: Request) -> Response:
    from virelo.gateway.app import proxy  # app imports this module

    return await proxy(
        request,
        "fim",
        "/completions",
        ("coder",),
        transform=to_completions,
        post=from_completions,
        default_model=DEFAULT_ALIAS,
        allow_stream=False,
    )
