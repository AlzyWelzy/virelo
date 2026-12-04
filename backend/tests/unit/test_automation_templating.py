# SPDX-License-Identifier: AGPL-3.0-or-later
"""Node templates: they format run data and cannot escape the sandbox or exhaust the worker."""

from __future__ import annotations

import pytest

from virelo.automation import templating
from virelo.automation.templating import REDACTED, TemplateProblem, check, clip, redact, render, render_value

CTX = {
    "trigger": {"body": {"name": "Ada", "items": {"a": 1}}},
    "nodes": {"search": {"output": {"results": [{"title": "One", "url": "https://a"}, {"title": "Two"}]}}},
    "data": {"items": "the key wins", "keys": [1, 2]},
}


@pytest.mark.parametrize(
    "src, expected",
    [
        ("plain text {not a template}", "plain text {not a template}"),
        ("Hi {{ trigger.body.name }}", "Hi Ada"),
        ("{{ trigger.body.name | upper }}", "ADA"),
        ("{{ nodes.search.output.results | map(attribute='title') | join(', ') }}", "One, Two"),
        ("{% for r in nodes.search.output.results %}- {{ r.title }}\n{% endfor %}", "- One\n- Two\n"),
        ("{{ nodes.missing.output.text | default('none') }}", "none"),
        ("{{ nodes.missing.output.deeper.still }}", ""),
        ("{{ data.items }}", "the key wins"),
        ("{{ 'a,b' .split(',') | length }}", "2"),
        ("{{ trigger.body | tojson }}", '{"name": "Ada", "items": {"a": 1}}'),
        ("{{ ('{\"x\": 5}' | fromjson).x }}", "5"),
        ("{{ 'abcdef' | truncate(3) }}", "abc…"),
        ("{{ range(3) | list | length }}", "3"),
        (
            "{% set ns = namespace(n=0) %}{% for i in range(4) %}{% set ns.n = ns.n + i %}{% endfor %}{{ ns.n }}",
            "6",
        ),
        ("{{ 2 ** 10 }}", "1024"),
    ],
)
def test_render(src, expected):
    assert render(src, CTX) == expected


@pytest.mark.parametrize(
    "src",
    [
        "{{ ''.__class__.__mro__ }}",
        "{{ trigger.__class__ }}",
        "{{ '{:999999999}'.format(1) }}",
        "{{ '{x:999999999}'.format_map({'x': 1}) }}",
        "{{ trigger.body['name'].format('{}') }}",
        "{{ data.keys.append(3) }}",
        "{{ trigger.update({'x': 1}) }}",
        "{{ range(100000) | list }}",
        "{{ 'x' * 1000000 }}",
        "{{ [1] * 1000000 }}",
        "{{ 10 ** 1000 }}",
        "{{ '%s' % 'x' }}",
        "{{ 'a' | replace('a', 'b' * 99999) | replace('b', 'cccccccccc') }}",
        "{{ lipsum() }}",
        "{{ cycler }}",
        "{{ [1] | batch(1000000000, 'x') | list }}",
        "{{ [1] | slice(1000000000, 'x') | list }}",
        "{{ secrets.X }}",
    ],
)
def test_sandbox_refuses(src):
    out = None
    try:
        out = render(src, CTX)
    except TemplateProblem:
        return
    # Some refusals surface as an undefined (empty) value instead of an error; never as Python internals.
    assert out in ("", "None"), out


@pytest.mark.parametrize(
    "src, message",
    [
        ("{% macro m() %}x{% endmacro %}", "macros"),
        ("{% call foo() %}x{% endcall %}", "call blocks"),
        ("{% include 'x' %}", "include"),
        ("{% import 'x' as y %}", "import"),
        ("{% extends 'x' %}", "extends"),
        ("{% for a in x %}{% for b in a %}{% for c in b %}{% endfor %}{% endfor %}{% endfor %}", "nested"),
        ("{{ unclosed ", "syntax error"),
    ],
)
def test_check_rejects(src, message):
    err = check(src)
    assert err is not None and message in err


def test_cpu_budget(monkeypatch):
    # Two nested loops of 1,000 doing string work and producing no output: stopped by the time budget.
    monkeypatch.setattr(templating, "MAX_RENDER_SECONDS", 0.2)
    src = (
        "{% set ns = namespace(s='') %}{% for i in range(1000) %}{% for j in range(1000) %}"
        "{% set ns.s = (ns.s ~ 'xxxxxxxxxx')[-50000:] %}{% endfor %}{% endfor %}{{ ns.s | length }}"
    )
    with pytest.raises(TemplateProblem, match="took longer"):
        render(src, {})
    monkeypatch.setattr(templating, "MAX_RENDER_SECONDS", 60)
    monkeypatch.setattr(templating, "MAX_RENDER_LINES", 5000)
    with pytest.raises(TemplateProblem, match="too much work"):
        render("{% for i in range(1000) %}{% for j in range(1000) %}{% endfor %}{% endfor %}", {})


def test_budget_restores_tracer():
    import sys

    def tracer(*_a):
        return None

    sys.settrace(tracer)
    try:
        render("{{ 1 }}", {})
        assert sys.gettrace() is tracer
    finally:
        sys.settrace(None)


def test_secret_bag():
    bag = templating.SecretBag({"TOKEN": "t0k3n-value"})
    ctx = {"secrets": bag}
    assert render("{{ secrets.TOKEN }}", ctx) == "t0k3n-value" and bag.used == {"TOKEN"}
    assert render("{{ secrets }}|{{ secrets | tojson }}|{{ secrets | string }}", ctx) == (
        '[secrets]|"[secrets]"|[secrets]'
    )
    for src in ("{{ secrets | list }}", "{% for k in secrets %}{% endfor %}", "{{ secrets._values }}"):
        with pytest.raises(TemplateProblem):
            render(src, {"secrets": templating.SecretBag({"TOKEN": "t0k3n-value"})})
    assert templating.uses_secrets("{{ secrets.X }}") and not templating.uses_secrets("{{ x.secrets }}")


def test_output_cap(monkeypatch):
    lim = templating.limits()
    monkeypatch.setattr(lim, "max_render_chars", 50)
    with pytest.raises(TemplateProblem, match="larger than 50"):
        render("{% for i in range(100) %}xxxxx{% endfor %}", {})


def test_template_length_cap(monkeypatch):
    lim = templating.limits()
    monkeypatch.setattr(lim, "max_template_chars", 10)
    assert "too long" in (check("{{ x }}" + " " * 20) or "")


def test_render_value_walks_json():
    assert render_value({"a": ["{{ trigger.body.name }}", 3, None], "b": True}, CTX) == {
        "a": ["Ada", 3, None],
        "b": True,
    }


def test_redact():
    secrets = ["s3cr3t-token"]
    v = {"h": {"Authorization": "Bearer s3cr3t-token"}, "l": ["s3cr3t-token", 1], "n": None}
    assert redact(v, secrets) == {"h": {"Authorization": f"Bearer {REDACTED}"}, "l": [REDACTED, 1], "n": None}
    assert redact("nothing here", []) == "nothing here"


def test_clip():
    out = clip({"a": "x" * 100, "c": "y" * 100, "b": list(range(50))}, max_chars=120)
    assert out["a"] == "x" * 100
    assert out["c"] == "y" * 20 + "…[truncated]"
    assert out["…"] == "[truncated]"
    assert clip(float("nan")) is None
    assert clip({"o": object()}, 100)["o"].startswith("<object")
