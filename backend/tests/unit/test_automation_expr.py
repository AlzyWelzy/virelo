# SPDX-License-Identifier: AGPL-3.0-or-later
"""The condition language: correct results, clear errors, and no way out of the sandbox."""

from __future__ import annotations

import pytest

from virelo.automation.expr import ExprError, check, eval_condition, evaluate, parse

CTX = {
    "trigger": {"body": {"title": "Draft: Release", "count": 3, "tags": ["a", "b"]}},
    "nodes": {
        "search": {"output": {"results": [{"score": 0.9, "title": "x"}, {"score": 0.2}], "count": 2}},
        "empty": {"output": {"results": []}},
    },
    "item": "z",
}


@pytest.mark.parametrize(
    "src, expected",
    [
        ("1 + 2 * 3 == 7", True),
        ("(1 + 2) * 3", 9),
        ("10 / 4", 2.5),
        ("10 % 4", 2),
        ("-3 + 5", 2),
        ("nodes.search.output.count > 1", True),
        ("nodes.search.output.results[0].score >= 0.5", True),
        ("nodes.search.output.results[-1].score", 0.2),
        ("nodes.search.output.results[5]", None),
        ("nodes.missing.output.x", None),
        ("len(nodes.search.output.results)", 2),
        ("len(nodes.empty.output.results) == 0", True),
        ("empty(nodes.empty.output.results)", True),
        ("contains(lower(trigger.body.title), 'draft')", True),
        ("'b' in trigger.body.tags", True),
        ("'c' not in trigger.body.tags", True),
        ("not (1 > 2)", True),
        ("true and false or true", True),
        ("null == None", True),
        ('startswith(trigger.body.title, "Draft")', True),
        ("max(1, 5, 3) - min([4, 2])", 3),
        ("round(2.345, 2)", 2.35),
        ("int('42') + float('0.5')", 42.5),
        ("str(3) + 'x'", "3x"),
        ("'a\\'b'", "a'b"),
        ("[1, 2, item]", [1, 2, "z"]),
        ("trigger['body']['count'] * 2", 6),
    ],
)
def test_evaluate(src, expected):
    assert evaluate(parse(src), CTX) == expected


def test_condition_truthiness():
    assert eval_condition("nodes.search.output.results", CTX) is True
    assert eval_condition("nodes.empty.output.results", CTX) is False


@pytest.mark.parametrize(
    "src",
    [
        "__import__('os')",
        "open('/etc/passwd')",
        "eval('1')",
        "lambda: 1",
        "x = 1",
        "1 +",
        "(1",
        "a if b else c",
        "'unterminated",
        "1 ; 2",
        "",
    ],
)
def test_rejected(src):
    with pytest.raises(ExprError):
        evaluate(parse(src), CTX)


def test_dunder_names_are_just_missing_keys():
    # Attribute syntax only reads dict keys, so Python internals are unreachable.
    assert evaluate(parse("trigger.__class__"), CTX) is None
    assert evaluate(parse("trigger.body.title.__len__"), CTX) is None
    assert evaluate(parse("nodes.__dict__"), CTX) is None


@pytest.mark.parametrize(
    "src, message",
    [
        ("1 / 0", "Division by zero"),
        ("'a' < 1", "Cannot compare"),
        ("'a' * 3", "needs a number"),
        ("len(5)", r"len\(\) needs"),
        ("unknown(1)", "Unknown function"),
        ("round(1, 99)", "digits"),
        ("99999999999 * 99999999999", "too large"),
    ],
)
def test_errors_are_explained(src, message):
    with pytest.raises(ExprError, match=message):
        evaluate(parse(src), CTX)


def test_limits():
    with pytest.raises(ExprError, match="too long"):
        parse("1 + " * 1000 + "1")
    with pytest.raises(ExprError):
        parse("(" * 60 + "1" + ")" * 60)
    with pytest.raises(ExprError, match="too large"):
        evaluate(parse("s + s"), {"s": "x" * 60_000})


def test_check_messages():
    assert check("nodes.a.output.count > 0") is None
    assert "position" in (check("nodes.a.output.count >") or "")
