# SPDX-License-Identifier: AGPL-3.0-or-later
"""The condition expression language: a tiny recursive-descent parser and evaluator. No eval, no Python
attribute access, no loops, no way to call anything but a fixed set of pure functions.

    nodes.search.output.results[0].score >= 0.5 and not contains(lower(trigger.body.title), "draft")

Grammar (lowest to highest precedence):

    expr    := or
    or      := and ("or" and)*
    and     := not ("and" not)*
    not     := "not" not | cmp
    cmp     := sum (("==" | "!=" | "<" | "<=" | ">" | ">=" | "in" | "not" "in") sum)?
    sum     := term (("+" | "-") term)*
    term    := unary (("*" | "/" | "%") unary)*
    unary   := "-" unary | postfix
    postfix := primary ("." NAME | "[" expr "]")*
    primary := NUMBER | STRING | "true" | "false" | "null" | NAME | NAME "(" args ")" | "(" expr ")"
             | "[" [expr ("," expr)*] "]"

Names look up keys of the context (trigger, nodes, run, item, index, ...). `.name` and `[key]` read dict
keys and list indexes only; a missing key gives null instead of an error.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

MAX_EXPR_CHARS = 2000
MAX_TOKENS = 600
MAX_DEPTH = 40
MAX_STR = 100_000


class ExprError(ValueError):
    """A syntax or evaluation error, with a message meant for the person who wrote the expression."""


# ---------------------------------------------------------------------------- tokens

_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
  | (?P<str>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>==|!=|<=|>=|[<>+\-*/%()\[\].,])
    """,
    re.VERBOSE,
)
_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "'": "'"}
KEYWORDS = {"and", "or", "not", "in", "true", "false", "null", "True", "False", "None"}


@dataclass(frozen=True)
class Tok:
    kind: str  # num | str | name | op | kw | end
    value: Any
    pos: int


def _unescape(body: str) -> str:
    out, i = [], 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            out.append(_ESCAPES.get(body[i + 1], body[i + 1]))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def tokenize(src: str) -> list[Tok]:
    if len(src) > MAX_EXPR_CHARS:
        raise ExprError(f"Expression is too long (over {MAX_EXPR_CHARS} characters).")
    toks: list[Tok] = []
    pos = 0
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        if not m:
            raise ExprError(f"Unexpected character {src[pos]!r} at position {pos + 1}.")
        kind = m.lastgroup or ""
        text = m.group()
        if kind == "num":
            toks.append(Tok("num", float(text) if any(c in text for c in ".eE") else int(text), pos))
        elif kind == "str":
            toks.append(Tok("str", _unescape(text[1:-1]), pos))
        elif kind == "name":
            toks.append(Tok("kw" if text in KEYWORDS else "name", text, pos))
        elif kind == "op":
            toks.append(Tok("op", text, pos))
        pos = m.end()
        if len(toks) > MAX_TOKENS:
            raise ExprError("Expression is too complex.")
    toks.append(Tok("end", None, len(src)))
    return toks


# ---------------------------------------------------------------------------- AST


@dataclass(frozen=True)
class Node:
    op: str
    args: tuple[Any, ...]


class _Parser:
    def __init__(self, toks: list[Tok]) -> None:
        self.toks = toks
        self.i = 0
        self.depth = 0

    def peek(self) -> Tok:
        return self.toks[self.i]

    def take(self) -> Tok:
        t = self.toks[self.i]
        self.i += 1
        return t

    def at(self, kind: str, value: Any = None) -> bool:
        t = self.peek()
        return t.kind == kind and (value is None or t.value == value)

    def expect(self, kind: str, value: Any = None) -> Tok:
        if not self.at(kind, value):
            t = self.peek()
            want = value or kind
            got = "the end" if t.kind == "end" else repr(t.value)
            raise ExprError(f"Expected {want!r} but found {got} at position {t.pos + 1}.")
        return self.take()

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ExprError("Expression is nested too deeply.")

    def parse(self) -> Node:
        n = self.expr()
        if not self.at("end"):
            t = self.peek()
            raise ExprError(f"Unexpected {t.value!r} at position {t.pos + 1}.")
        return n

    def expr(self) -> Node:
        self._enter()
        try:
            return self.or_()
        finally:
            self.depth -= 1

    def or_(self) -> Node:
        n = self.and_()
        while self.at("kw", "or"):
            self.take()
            n = Node("or", (n, self.and_()))
        return n

    def and_(self) -> Node:
        n = self.not_()
        while self.at("kw", "and"):
            self.take()
            n = Node("and", (n, self.not_()))
        return n

    def not_(self) -> Node:
        if self.at("kw", "not"):
            self.take()
            self._enter()
            try:
                return Node("not", (self.not_(),))
            finally:
                self.depth -= 1
        return self.cmp()

    def cmp(self) -> Node:
        left = self.sum()
        t = self.peek()
        if t.kind == "op" and t.value in ("==", "!=", "<", "<=", ">", ">="):
            self.take()
            return Node(t.value, (left, self.sum()))
        if t.kind == "kw" and t.value == "in":
            self.take()
            return Node("in", (left, self.sum()))
        nxt = self.toks[self.i + 1] if t.kind != "end" else t
        if t.kind == "kw" and t.value == "not" and nxt.kind == "kw" and nxt.value == "in":
            self.i += 2
            return Node("not", (Node("in", (left, self.sum())),))
        return left

    def sum(self) -> Node:
        n = self.term()
        while self.peek().kind == "op" and self.peek().value in ("+", "-"):
            op = self.take().value
            n = Node(op, (n, self.term()))
        return n

    def term(self) -> Node:
        n = self.unary()
        while self.peek().kind == "op" and self.peek().value in ("*", "/", "%"):
            op = self.take().value
            n = Node(op, (n, self.unary()))
        return n

    def unary(self) -> Node:
        if self.at("op", "-"):
            self.take()
            self._enter()
            try:
                return Node("neg", (self.unary(),))
            finally:
                self.depth -= 1
        return self.postfix()

    def postfix(self) -> Node:
        n = self.primary()
        while True:
            if self.at("op", "."):
                self.take()
                t = self.peek()
                if t.kind not in ("name", "kw"):
                    raise ExprError(f"Expected a name after '.' at position {t.pos + 1}.")
                self.take()
                n = Node("get", (n, Node("lit", (t.value,))))
            elif self.at("op", "["):
                self.take()
                key = self.expr()
                self.expect("op", "]")
                n = Node("get", (n, key))
            else:
                return n

    def primary(self) -> Node:
        t = self.take()
        if t.kind in ("num", "str"):
            return Node("lit", (t.value,))
        if t.kind == "kw" and t.value in ("true", "True"):
            return Node("lit", (True,))
        if t.kind == "kw" and t.value in ("false", "False"):
            return Node("lit", (False,))
        if t.kind == "kw" and t.value in ("null", "None"):
            return Node("lit", (None,))
        if t.kind == "name":
            if self.at("op", "("):
                if t.value not in FUNCTIONS:
                    raise ExprError(
                        f"Unknown function {t.value!r}. Available: {', '.join(sorted(FUNCTIONS))}."
                    )
                self.take()
                args: list[Node] = []
                if not self.at("op", ")"):
                    args.append(self.expr())
                    while self.at("op", ","):
                        self.take()
                        args.append(self.expr())
                self.expect("op", ")")
                return Node("call", (t.value, tuple(args)))
            return Node("var", (t.value,))
        if t.kind == "op" and t.value == "(":
            n = self.expr()
            self.expect("op", ")")
            return n
        if t.kind == "op" and t.value == "[":
            items: list[Node] = []
            if not self.at("op", "]"):
                items.append(self.expr())
                while self.at("op", ","):
                    self.take()
                    items.append(self.expr())
            self.expect("op", "]")
            return Node("list", tuple(items))
        got = "the end of the expression" if t.kind == "end" else repr(t.value)
        raise ExprError(f"Unexpected {got} at position {t.pos + 1}.")


def parse(src: str) -> Node:
    if not src or not src.strip():
        raise ExprError("The expression is empty.")
    return _Parser(tokenize(src)).parse()


# ---------------------------------------------------------------------------- evaluation


def _num(v: Any, what: str) -> float | int:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ExprError(f"{what} needs a number, got {_tname(v)}.")
    return v


def _tname(v: Any) -> str:
    if v is None:
        return "null"
    return {bool: "boolean", int: "number", float: "number", str: "text", list: "list", dict: "object"}.get(
        type(v), type(v).__name__
    )


def _cap(v: Any) -> Any:
    if isinstance(v, (str, list)) and len(v) > MAX_STR:
        raise ExprError("Result is too large.")
    return v


def _len(v: Any) -> int:
    if v is None:
        return 0
    if isinstance(v, (str, list, dict)):
        return len(v)
    raise ExprError(f"len() needs text, a list or an object, got {_tname(v)}.")


def _str(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return _cap(str(v))


def _to_int(v: Any) -> int:
    try:
        if isinstance(v, str):
            return int(float(v.strip()))
        return int(v)
    except (TypeError, ValueError, OverflowError):
        raise ExprError(f"Cannot convert {_tname(v)} to a whole number.") from None


def _to_float(v: Any) -> float:
    try:
        f = float(v.strip() if isinstance(v, str) else v)
    except (TypeError, ValueError):
        raise ExprError(f"Cannot convert {_tname(v)} to a number.") from None
    if math.isnan(f) or math.isinf(f):
        raise ExprError("Not a finite number.")
    return f


def _text(v: Any, fn: str) -> str:
    if not isinstance(v, str):
        raise ExprError(f"{fn}() needs text, got {_tname(v)}.")
    return v


def _member(needle: Any, hay: list | dict) -> bool:
    try:
        return needle in hay
    except TypeError:  # a list or object as a key of an object: unhashable
        raise ExprError("Only text or a number can be looked up in an object.") from None


def _contains(a: Any, b: Any) -> bool:
    if a is None:
        return False
    if isinstance(a, str):
        return _str(b) in a
    if isinstance(a, (list, dict)):
        return _member(b, a)
    raise ExprError(f"contains() needs text, a list or an object, got {_tname(a)}.")


def _minmax(fn, *args: Any) -> Any:
    vals = list(args[0]) if len(args) == 1 and isinstance(args[0], list) else list(args)
    if not vals:
        raise ExprError(f"{fn.__name__}() needs at least one value.")
    if len(vals) > 10_000:
        raise ExprError("Too many values.")
    try:
        return fn(vals)
    except TypeError:
        raise ExprError(f"{fn.__name__}() cannot compare these values.") from None


def _round(v: Any, nd: Any = 0) -> float | int:
    n = _num(v, "round()")
    d = _to_int(nd)
    if not 0 <= d <= 12:
        raise ExprError("round() digits must be between 0 and 12.")
    return round(n, d) if d else round(n)


FUNCTIONS: dict[str, Any] = {
    "len": _len,
    "lower": lambda v: _text(v, "lower").lower(),
    "upper": lambda v: _text(v, "upper").upper(),
    "trim": lambda v: _text(v, "trim").strip(),
    "str": _str,
    "int": _to_int,
    "float": _to_float,
    "bool": lambda v: bool(v),
    "abs": lambda v: abs(_num(v, "abs()")),
    "min": lambda *a: _minmax(min, *a),
    "max": lambda *a: _minmax(max, *a),
    "round": _round,
    "contains": _contains,
    "startswith": lambda a, b: _text(a, "startswith").startswith(_str(b)),
    "endswith": lambda a, b: _text(a, "endswith").endswith(_str(b)),
    "empty": lambda v: v is None or (isinstance(v, (str, list, dict)) and len(v) == 0),
}


def _get(obj: Any, key: Any) -> Any:
    if isinstance(obj, dict):
        return obj.get(key if isinstance(key, str) else str(key))
    if isinstance(obj, (list, str)) and isinstance(key, int) and not isinstance(key, bool):
        return obj[key] if -len(obj) <= key < len(obj) else None
    return None


def _compare(op: str, a: Any, b: Any) -> bool:
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    numeric = all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (a, b))
    if not numeric and not (isinstance(a, str) and isinstance(b, str)):
        raise ExprError(f"Cannot compare {_tname(a)} with {_tname(b)} using {op}.")
    return {"<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]


def _arith(op: str, a: Any, b: Any) -> Any:
    if op == "+":
        if isinstance(a, str) and isinstance(b, str):
            return _cap(a + b)
        if isinstance(a, list) and isinstance(b, list):
            return _cap(a + b)
        return _num(a, "+") + _num(b, "+")
    x, y = _num(a, op), _num(b, op)
    if op == "-":
        return x - y
    if op == "*":
        r = x * y
        if isinstance(r, int) and abs(r) > 10**18:
            raise ExprError("Number is too large.")
        return r
    if y == 0:
        raise ExprError("Division by zero.")
    return x / y if op == "/" else x % y


def evaluate(node: Node, ctx: dict[str, Any]) -> Any:
    op, a = node.op, node.args
    if op == "lit":
        return a[0]
    if op == "var":
        return ctx.get(a[0])
    if op == "get":
        return _get(evaluate(a[0], ctx), evaluate(a[1], ctx))
    if op == "list":
        return [evaluate(x, ctx) for x in a]
    if op == "and":
        return bool(evaluate(a[0], ctx)) and bool(evaluate(a[1], ctx))
    if op == "or":
        return bool(evaluate(a[0], ctx)) or bool(evaluate(a[1], ctx))
    if op == "not":
        return not evaluate(a[0], ctx)
    if op == "neg":
        return -_num(evaluate(a[0], ctx), "-")
    if op == "in":
        needle, hay = evaluate(a[0], ctx), evaluate(a[1], ctx)
        if hay is None:
            return False
        if isinstance(hay, str):
            return _str(needle) in hay
        if isinstance(hay, (list, dict)):
            return _member(needle, hay)
        raise ExprError(f"'in' needs text, a list or an object on the right, got {_tname(hay)}.")
    if op in ("==", "!=", "<", "<=", ">", ">="):
        return _compare(op, evaluate(a[0], ctx), evaluate(a[1], ctx))
    if op in ("+", "-", "*", "/", "%"):
        return _arith(op, evaluate(a[0], ctx), evaluate(a[1], ctx))
    if op == "call":
        name, args = a
        vals = [evaluate(x, ctx) for x in args]
        try:
            return FUNCTIONS[name](*vals)
        except TypeError:
            raise ExprError(f"Wrong number of arguments for {name}().") from None
    raise ExprError(f"Unsupported operation {op}.")  # pragma: no cover


def eval_condition(src: str, ctx: dict[str, Any]) -> bool:
    try:
        return bool(evaluate(parse(src), ctx))
    except RecursionError:
        raise ExprError("Expression is nested too deeply.") from None


def check(src: str) -> str | None:
    """Syntax check for the editor: returns an error message, or None when the expression parses."""
    try:
        parse(src)
    except ExprError as e:
        return str(e)
    return None
