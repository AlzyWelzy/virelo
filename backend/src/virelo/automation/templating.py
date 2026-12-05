# SPDX-License-Identifier: AGPL-3.0-or-later
"""Templates for node fields: Jinja2 in a locked-down sandbox.

On top of Jinja2's ImmutableSandboxedEnvironment (no underscore attributes, no mutation of lists or dicts,
sandboxed str.format), Virelo:

- allows attribute access only to dict keys and a short list of harmless str/dict/list methods,
- replaces the filter set with an allowlist, and wraps filters that could allocate huge strings,
- rejects macros, call blocks, includes/imports/extends and loops nested more than two deep,
- caps `range()` at 1,000 items, string/list repetition and exponents, and refuses `%` and `str.format`
  string formatting (a format width can allocate gigabytes),
- stops rendering once the output passes a size limit, and after a CPU-time budget (a trace hook counts the
  template's own lines and checks a deadline on every function call, so loops cannot spin for long),
- exposes workspace secrets only through a `SecretBag` that records which secrets a template read (so the HTTP
  node can enforce each secret's allowed hosts) and that cannot be listed, iterated or serialised.

So a template can read the run's data and format it, but cannot run code, reach Python internals, read
files, or make the worker spend unbounded CPU or memory.
"""

from __future__ import annotations

import json
import math
import operator
import sys
import time
from typing import Any

from jinja2 import meta
from jinja2 import nodes as jnodes
from jinja2.exceptions import SecurityError, TemplateError, TemplateSyntaxError, UndefinedError
from jinja2.runtime import ChainableUndefined, Context
from jinja2.sandbox import ImmutableSandboxedEnvironment
from jinja2.utils import Namespace, pass_environment, pass_eval_context

from virelo.automation.limits import limits

MAX_RANGE = 1000
MAX_REPEAT = 100_000
MAX_LOOP_NESTING = 2
MAX_BATCH = 1000
# CPU budget of one render: wall-clock seconds and executed template lines.
MAX_RENDER_SECONDS = 2.0
MAX_RENDER_LINES = 2_000_000
TEMPLATE_FILENAME = "<template>"


class TemplateProblem(ValueError):
    """A template could not be parsed or rendered; the message is meant for the workflow author."""


_SAFE_METHODS: dict[type, frozenset[str]] = {
    str: frozenset(
        {
            "lower",
            "upper",
            "strip",
            "lstrip",
            "rstrip",
            "split",
            "splitlines",
            "startswith",
            "endswith",
            "title",
            "capitalize",
            "count",
            "find",
            "isdigit",
            "isalpha",
            "isalnum",
            "isspace",
        }
    ),
    dict: frozenset({"get", "keys", "values", "items"}),
    list: frozenset({"index", "count"}),
    tuple: frozenset({"index", "count"}),
}


def _safe_range(*args: int) -> range:
    r = range(*args)
    if len(r) > MAX_RANGE:
        raise SecurityError(f"range() is limited to {MAX_RANGE} items")
    return r


def _sized(n: int) -> None:
    if n > MAX_REPEAT:
        raise SecurityError("result would be too large")


# Largest value (characters, or items plus the characters in them) that `*`, `+`, `join`, `sum` and
# namespace assignments may build. Without it `(["x"*100000]*100000)|join` built a 10 GB string on the worker.
MAX_VALUE = 2_000_000


def _weight(v: Any, limit: int = MAX_VALUE) -> int:
    """About how much memory `v` holds: string lengths plus item counts, nested. Stops counting past `limit`."""
    total, stack = 0, [v]
    while stack and total <= limit:
        x = stack.pop()
        if isinstance(x, str | bytes):
            total += len(x)
        elif isinstance(x, dict):
            total += len(x)
            stack.extend(x.keys())
            stack.extend(x.values())
        elif isinstance(x, list | tuple | set | frozenset):
            total += len(x)
            stack.extend(x)
        else:
            total += 1
    return total


def _bounded(total: int) -> None:
    if total > MAX_VALUE:
        raise SecurityError("result would be too large")


@pass_eval_context
def _join(eval_ctx: Any, value: Any, d: str = "", attribute: Any = None) -> str:
    items = list(value)
    _bounded(_weight(items) + len(str(d)) * max(len(items) - 1, 0))
    return _BASE_FILTERS["join"](eval_ctx, items, d, attribute)


@pass_environment
def _sum(environment: Any, iterable: Any, attribute: Any = None, start: Any = 0) -> Any:
    items = list(iterable)
    if isinstance(start, str | list | tuple) or any(isinstance(x, str | list | tuple) for x in items):
        _bounded(_weight(items) + _weight(start))
    return _BASE_FILTERS["sum"](environment, items, attribute, start)


class _BoundedNamespace(Namespace):
    """`namespace()` whose values cannot grow without bound (doubling a string in a loop)."""

    def __setitem__(self, name: str, value: Any) -> None:
        _bounded(_weight(value))
        super().__setitem__(name, value)


def _replace(s: Any, old: Any, new: Any, count: int | None = None) -> str:
    s, old, new = str(s), str(old), str(new)
    hits = s.count(old) if old else len(s) + 1
    if count is not None:
        hits = min(hits, max(0, int(count)))
    _sized(len(s) + hits * max(0, len(new) - len(old)))
    return s.replace(old, new, -1 if count is None else max(0, int(count)))


def _truncate(s: Any, length: int = 255, end: str = "…") -> str:
    s = str(s)
    length = max(0, int(length))
    return s if len(s) <= length else s[:length].rstrip() + str(end)[:20]


def _indent(s: Any, width: int = 2) -> str:
    width = max(0, min(int(width), 40))
    return "\n".join((" " * width + line) if line else line for line in str(s).splitlines())


def _tojson(v: Any, indent: int | None = None) -> str:
    out = json.dumps(v, ensure_ascii=False, default=str, indent=min(int(indent), 8) if indent else None)
    _sized(len(out) // 4)  # generous: JSON of data the run already holds
    return out


def _fromjson(s: Any) -> Any:
    try:
        return json.loads(str(s))
    except ValueError as e:
        raise TemplateProblem(f"fromjson: not valid JSON ({e.msg})") from None


def _batch(value: Any, linecount: Any, fill_with: Any = None) -> Any:
    n = int(linecount)
    if not 1 <= n <= MAX_BATCH:
        raise SecurityError(f"batch() size must be between 1 and {MAX_BATCH}")
    return _BASE_FILTERS["batch"](value, n, fill_with)


def _slice(value: Any, slices: Any, fill_with: Any = None) -> Any:
    n = int(slices)
    if not 1 <= n <= MAX_BATCH:
        raise SecurityError(f"slice() count must be between 1 and {MAX_BATCH}")
    return _BASE_FILTERS["slice"](value, n, fill_with)


class SecretBag:
    """Workspace secrets as templates see them (`{{ secrets.NAME }}`).

    Reading a secret is only possible by name, and every read is recorded in `used`, so the HTTP request node
    can check the destination against each secret's allowed hosts. A bag created with `allowed=False` (every
    node type except http.request) refuses all reads. The bag cannot be iterated, listed or serialised: its
    string form is a placeholder.
    """

    __slots__ = ("_allowed", "_values", "reads", "used")

    def __init__(self, values: dict[str, str] | None = None, *, allowed: bool = True) -> None:
        self._values = dict(values or {})
        self._allowed = allowed
        self.used: set[str] = set()
        self.reads = 0  # every read, so a caller can tell whether one template read any secret

    def read(self, name: Any) -> str:
        if not self._allowed:
            raise SecurityError("secrets can only be used in HTTP request steps")
        key = str(name)
        if key not in self._values:
            raise SecurityError(f"there is no secret named {key!r} in this workspace")
        self.used.add(key)
        self.reads += 1
        return self._values[key]

    def __str__(self) -> str:
        return "[secrets]"

    __repr__ = __str__


class _RenderBudget:
    """sys.settrace hook bounding the CPU a render may use (see module docstring)."""

    def __init__(self) -> None:
        self.deadline = time.monotonic() + MAX_RENDER_SECONDS
        self.lines = 0

    def _check(self) -> None:
        if time.monotonic() > self.deadline:
            raise SecurityError(f"the template took longer than {MAX_RENDER_SECONDS:g} s to render")

    def on_call(self, frame: Any, event: str, arg: Any) -> Any:
        self._check()
        return self.on_line if frame.f_code.co_filename == TEMPLATE_FILENAME else None

    def on_line(self, frame: Any, event: str, arg: Any) -> Any:
        if event == "line":
            self.lines += 1
            if self.lines > MAX_RENDER_LINES:
                raise SecurityError("the template does too much work")
            self._check()
        return self.on_line


class _Env(ImmutableSandboxedEnvironment):
    intercepted_binops = frozenset({"*", "**", "%", "//", "+"})

    def is_safe_attribute(self, obj: Any, attr: str, value: Any) -> bool:
        if not super().is_safe_attribute(obj, attr, value):
            return False
        if isinstance(obj, Namespace):
            return True
        for t, allowed in _SAFE_METHODS.items():
            if isinstance(obj, t):
                return attr in allowed
        # loop.index, loop.first, ... are attributes of Jinja's LoopContext
        return type(obj).__name__ in ("LoopContext", "AsyncLoopContext")

    def wrap_str_format(self, value: Any) -> Any:
        # Jinja sandboxes str.format/format_map rather than refusing them, but a format spec such as
        # '{:999999999}' still allocates a huge string. Templates have filters for formatting instead.
        wrapped = super().wrap_str_format(value)
        if wrapped is None:
            return None

        def refuse(*_a: Any, **_k: Any) -> str:
            raise SecurityError("str.format is not available; use filters instead")

        return refuse

    def getattr(self, obj: Any, attribute: str) -> Any:
        if isinstance(obj, SecretBag):
            return obj.read(attribute)
        # Data first: {{ x.items }} on a dict with an "items" key means the key, not dict.items.
        if isinstance(obj, dict) and attribute in obj:
            return obj[attribute]
        return super().getattr(obj, attribute)

    def getitem(self, obj: Any, argument: Any) -> Any:
        if isinstance(obj, SecretBag):
            return obj.read(argument)
        return super().getitem(obj, argument)

    def call_binop(self, context: Context, operator_: str, left: Any, right: Any) -> Any:
        if operator_ == "*":
            for seq, n in ((left, right), (right, left)):
                if isinstance(seq, (str, list, tuple)) and isinstance(n, int) and not isinstance(n, bool):
                    _sized(len(seq) * max(n, 0))
                    _bounded(_weight(seq, MAX_VALUE // max(n, 1) + 1) * max(n, 0))
        elif operator_ == "+":
            if isinstance(left, (str, list, tuple)) and isinstance(right, (str, list, tuple)):
                _bounded(_weight(left) + _weight(right))
        elif operator_ == "**":
            if isinstance(right, (int, float)) and abs(right) > 64:
                raise SecurityError("exponent too large")
            if isinstance(left, (int, float)) and abs(left) > 10**12:
                raise SecurityError("base too large")
        elif operator_ == "%" and isinstance(left, str):
            raise SecurityError("%-formatting is not available; use filters instead")
        return self.binop_table[operator_](left, right)


def _build_env() -> _Env:
    env = _Env(
        autoescape=False,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=False,
        undefined=ChainableUndefined,
    )
    base = env.filters
    allowed = [
        "abs",
        "attr",
        "batch",
        "capitalize",
        "count",
        "default",
        "d",
        "dictsort",
        "escape",
        "e",
        "first",
        "float",
        "groupby",
        "int",
        "join",
        "last",
        "length",
        "list",
        "lower",
        "map",
        "max",
        "min",
        "reject",
        "rejectattr",
        "replace",
        "reverse",
        "round",
        "safe",
        "select",
        "selectattr",
        "slice",
        "sort",
        "string",
        "striptags",
        "sum",
        "title",
        "trim",
        "unique",
        "upper",
        "urlencode",
        "wordcount",
        "items",
    ]
    env.filters = {name: base[name] for name in allowed if name in base}
    env.filters.update(
        replace=_replace,
        truncate=_truncate,
        indent=_indent,
        tojson=_tojson,
        fromjson=_fromjson,
        batch=_batch,
        slice=_slice,
        join=_join,
        sum=_sum,
    )
    env.globals = {"range": _safe_range, "dict": dict, "namespace": _BoundedNamespace}
    env.tests = {k: v for k, v in env.tests.items()}
    env.binop_table = dict(env.binop_table)
    env.binop_table.setdefault("//", operator.floordiv)
    return env


_BASE_FILTERS = dict(ImmutableSandboxedEnvironment().filters)
ENV = _build_env()


def _loop_depth(node: jnodes.Node, depth: int = 0) -> int:
    here = depth + (1 if isinstance(node, jnodes.For) else 0)
    deepest = here
    for child in node.iter_child_nodes():
        deepest = max(deepest, _loop_depth(child, here))
    return deepest


def _check_ast(ast: jnodes.Template) -> None:
    for kind, what in (
        (jnodes.Macro, "macros"),
        (jnodes.CallBlock, "call blocks"),
        (jnodes.Extends, "extends"),
        (jnodes.Include, "include"),
        (jnodes.Import, "import"),
        (jnodes.FromImport, "import"),
    ):
        if next(ast.find_all(kind), None) is not None:
            raise TemplateProblem(f"Templates cannot use {what}.")
    if _loop_depth(ast) > MAX_LOOP_NESTING:
        raise TemplateProblem(f"Loops can be nested at most {MAX_LOOP_NESTING} deep.")


def is_template(s: str) -> bool:
    return "{{" in s or "{%" in s


def compile_template(src: str):
    lim = limits()
    if len(src) > lim.max_template_chars:
        raise TemplateProblem(f"Template is too long (over {lim.max_template_chars} characters).")
    try:
        ast = ENV.parse(src)
    except TemplateSyntaxError as e:
        raise TemplateProblem(f"Template syntax error on line {e.lineno}: {e.message}") from None
    _check_ast(ast)
    return ENV.from_string(src)


def uses_secrets(src: str) -> bool:
    """Whether a template refers to `secrets` (for the editor: secrets work only in HTTP request steps)."""
    if not is_template(src):
        return False
    try:
        return "secrets" in meta.find_undeclared_variables(ENV.parse(src))
    except TemplateSyntaxError:
        return False


def check(src: str) -> str | None:
    """Syntax check for the editor: an error message, or None."""
    if not is_template(src):
        return None
    try:
        compile_template(src)
    except TemplateProblem as e:
        return str(e)
    return None


def render(src: str, ctx: dict[str, Any]) -> str:
    """Render a template string. Plain strings (no {{ or {%) are returned unchanged."""
    if not is_template(src):
        return src
    tmpl = compile_template(src)
    cap = limits().max_render_chars
    out: list[str] = []
    size = 0
    previous = sys.gettrace()
    budget = _RenderBudget()
    try:
        sys.settrace(budget.on_call)
        for piece in tmpl.generate(ctx):
            size += len(piece)
            if size > cap:
                raise TemplateProblem(f"Template output is larger than {cap} characters.")
            out.append(piece)
    except TemplateProblem:
        raise
    except SecurityError as e:
        raise TemplateProblem(f"Not allowed in templates: {e}") from None
    except UndefinedError as e:
        raise TemplateProblem(f"Template error: {e.message}") from None
    except (TemplateError, TypeError, ValueError, ArithmeticError, LookupError) as e:
        raise TemplateProblem(f"Template error: {type(e).__name__}: {e}") from None
    except RecursionError:
        raise TemplateProblem("Template is nested too deeply.") from None
    finally:
        sys.settrace(previous)
    return "".join(out)


def render_value(value: Any, ctx: dict[str, Any], depth: int = 0) -> Any:
    """Render every string leaf of a JSON-like value (dicts, lists, strings); other leaves pass through."""
    if depth > 20:
        raise TemplateProblem("Value is nested too deeply.")
    if isinstance(value, str):
        return render(value, ctx)
    if isinstance(value, dict):
        return {str(k): render_value(v, ctx, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [render_value(v, ctx, depth + 1) for v in value]
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return value


# ---------------------------------------------------------------------------- secrets in history

REDACTED = "[secret]"


def redact(value: Any, secrets: list[str], depth: int = 0) -> Any:
    """Replace every occurrence of a secret value in strings, so run history never shows one."""
    if not secrets or depth > 40:
        return value
    if isinstance(value, str):
        for s in secrets:
            if s and s in value:
                value = value.replace(s, REDACTED)
        return value
    if isinstance(value, dict):
        return {k: redact(v, secrets, depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, secrets, depth + 1) for v in value]
    return value


def clip(value: Any, max_chars: int | None = None) -> Any:
    """Bound the size of a JSON-like value before it is stored: long strings and lists are truncated."""
    cap = max_chars or limits().max_step_output_chars
    budget = [cap]

    def walk(v: Any, depth: int) -> Any:
        if depth > 30:
            return "[nested too deeply]"
        if isinstance(v, str):
            take = max(0, min(len(v), budget[0]))
            budget[0] -= take
            return v if take == len(v) else v[:take] + "…[truncated]"
        if isinstance(v, dict):
            out = {}
            for k, x in v.items():
                if budget[0] <= 0:
                    out["…"] = "[truncated]"
                    break
                out[str(k)[:200]] = walk(x, depth + 1)
            return out
        if isinstance(v, (list, tuple)):
            out_l = []
            for x in v:
                if budget[0] <= 0:
                    out_l.append("[truncated]")
                    break
                out_l.append(walk(x, depth + 1))
            return out_l
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return None
        if v is None or isinstance(v, (bool, int, float)):
            budget[0] -= 8
            return v
        return walk(str(v), depth + 1)

    return walk(value, 0)
