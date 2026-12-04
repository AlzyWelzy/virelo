# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import pytest
from pydantic import ValidationError

from virelo.evals import scoring as S


def check(spec: dict):
    return S.parse_checks([spec])[0]


def test_exact_normalises_whitespace_and_case():
    c = check({"type": "exact"})
    assert S.run_check(c, "  Paris\n", "paris")["passed"]
    assert not S.run_check(c, "Paris, France", "paris")["passed"]
    cs = check({"type": "exact", "value": "Paris", "case_sensitive": True})
    assert not S.run_check(cs, "paris", "")["passed"]


def test_contains_all_any_and_expected_fallback():
    assert S.run_check(check({"type": "contains"}), "The answer is 42.", "42")["passed"]
    r = S.run_check(check({"type": "contains", "values": ["alpha", "beta"]}), "alpha only", "")
    assert not r["passed"] and "beta" in r["detail"]
    assert S.run_check(check({"type": "contains", "values": ["alpha", "beta"], "mode": "any"}), "alpha", "")[
        "passed"
    ]
    assert not S.run_check(check({"type": "contains"}), "x", "")["passed"]  # nothing to look for


def test_not_contains():
    c = check({"type": "not_contains", "values": ["as an ai"]})
    assert S.run_check(c, "Sure.", "")["passed"]
    assert not S.run_check(c, "As an AI, I cannot", "")["passed"]


def test_regex_and_invalid_pattern_rejected():
    c = check({"type": "regex", "pattern": r"\b\d{4}-\d{2}-\d{2}\b"})
    assert S.run_check(c, "on 2026-12-04", "")["passed"]
    assert not S.run_check(c, "tomorrow", "")["passed"]
    with pytest.raises(ValidationError):
        check({"type": "regex", "pattern": "(unclosed"})


def test_regex_timeout_cannot_stall(monkeypatch):
    monkeypatch.setattr(S, "REGEX_TIMEOUT_S", 0.05)
    c = check({"type": "regex", "pattern": r"(a|aa)+$"})
    r = S.run_check(c, "a" * 40 + "!", "")
    assert not r["passed"] and "too long" in r["detail"]


def test_json_schema_check_and_extraction():
    schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "age": {"type": "integer", "minimum": 0}},
        "required": ["name", "age"],
    }
    c = check({"type": "json_schema", "schema": schema})
    assert S.run_check(c, '{"name": "Ada", "age": 36}', "")["passed"]
    assert S.run_check(c, 'Here you go:\n```json\n{"name": "Ada", "age": 36}\n```', "")["passed"]
    assert S.run_check(c, 'Result: {"name": "Ada", "age": 36} done', "")["passed"]
    bad = S.run_check(c, '{"name": "Ada", "age": -1}', "")
    assert not bad["passed"] and "age" in bad["detail"]
    assert not S.run_check(c, "no json here", "")["passed"]
    # The schema round-trips under its public name.
    assert S.dump_checks([c])[0]["schema"] == schema


def test_invalid_schema_and_unknown_type_rejected():
    with pytest.raises(ValidationError):
        check({"type": "json_schema", "schema": {"type": "not-a-type"}})
    with pytest.raises(ValidationError):
        check({"type": "telepathy"})
    with pytest.raises(ValidationError):
        check({"type": "contains", "values": ["x"], "unexpected": 1})


def test_remote_refs_are_not_fetched():
    c = check({"type": "json_schema", "schema": {"$ref": "https://example.invalid/schema.json"}})
    r = S.run_check(c, "{}", "")
    assert not r["passed"]


def test_effective_checks_implicit_contains():
    assert S.effective_checks([], "") == []
    implicit = S.effective_checks([], "42")
    assert len(implicit) == 1 and implicit[0].type == "contains"
    explicit = S.effective_checks([{"type": "exact"}], "42")
    assert explicit[0].type == "exact"


def test_score_case():
    ok = {"passed": True}
    bad = {"passed": False}
    assert S.score_case([], None, "") == (1.0, True)
    assert S.score_case([ok, bad], None, "") == (0.5, False)
    assert S.score_case([ok], {"normalized": 0.75, "passed": True}, "") == (0.875, True)
    assert S.score_case([ok], {"normalized": 0.25, "passed": False}, "") == (0.625, False)
    assert S.score_case([ok], {"error": "boom"}, "") == (0.5, False)
    assert S.score_case([ok], None, "Timed out") == (0.0, False)


def test_json_schema_patterns_are_time_limited(monkeypatch):
    c = check(
        {
            "type": "json_schema",
            "schema": {
                "type": "object",
                "properties": {"code": {"type": "string", "pattern": "^[A-Z]{3}-\\d+$"}},
            },
        }
    )
    assert S.run_check(c, '{"code": "ABC-12"}', "")["passed"]
    bad = S.run_check(c, '{"code": "abc"}', "")
    assert not bad["passed"] and "does not match" in bad["detail"]

    def slow(*a, **k):
        raise TimeoutError

    monkeypatch.setattr(S.regex, "search", slow)
    r = S.run_check(c, '{"code": "ABC-12"}', "")
    assert not r["passed"] and "too long" in r["detail"]


def test_json_schema_pattern_properties_refused():
    with pytest.raises(ValidationError):
        check({"type": "json_schema", "schema": {"type": "object", "patternProperties": {"^a": {}}}})
    with pytest.raises(ValidationError):
        check({"type": "json_schema", "schema": {"items": [{"type": "string", "pattern": "(unclosed"}]}})
