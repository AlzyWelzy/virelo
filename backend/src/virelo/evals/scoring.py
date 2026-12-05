# SPDX-License-Identifier: AGPL-3.0-or-later
"""Automatic checks for evaluation cases: exact match, contains, does-not-contain, regex and JSON schema.

All checks are deterministic and cheap. Regular expressions run with a time limit (the `regex` module's
timeout), so a pathological pattern cannot stall a worker. JSON schemas are validated with `jsonschema`
(Draft 2020-12); remote `$ref`s are never fetched, and the schema keyword `pattern` uses the same time-limited
matcher (`patternProperties`, which jsonschema would match without a limit, is refused).
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

import regex
from jsonschema import Draft202012Validator, validators
from jsonschema.exceptions import SchemaError, ValidationError
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

MAX_PATTERN = 500
MAX_SCHEMA_BYTES = 20_000
MAX_SCORED_CHARS = 200_000
REGEX_TIMEOUT_S = 1.0


class _Check(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    label: str = Field(default="", max_length=120)


class ExactCheck(_Check):
    type: Literal["exact"]
    value: str | None = Field(default=None, max_length=20_000)  # None = the case's expected answer
    case_sensitive: bool = False


class ContainsCheck(_Check):
    type: Literal["contains"]
    values: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(
        default_factory=list, max_length=50
    )
    mode: Literal["all", "any"] = "all"
    case_sensitive: bool = False


class NotContainsCheck(_Check):
    type: Literal["not_contains"]
    values: list[Annotated[str, Field(min_length=1, max_length=2000)]] = Field(min_length=1, max_length=50)
    case_sensitive: bool = False


class RegexCheck(_Check):
    type: Literal["regex"]
    pattern: str = Field(min_length=1, max_length=MAX_PATTERN)
    ignore_case: bool = False

    @field_validator("pattern")
    @classmethod
    def _compiles(cls, v: str) -> str:
        try:
            regex.compile(v)
        except regex.error as e:
            raise ValueError(f"invalid regular expression: {e}") from e
        return v


def _schema_problems(node: Any) -> str | None:
    """Refuse schema features that would run regular expressions without a time limit."""
    if isinstance(node, dict):
        if "patternProperties" in node:
            return "patternProperties is not supported; use properties (with pattern) instead"
        pat = node.get("pattern")
        if isinstance(pat, str):
            try:
                regex.compile(pat)
            except regex.error as e:
                return f"invalid pattern {pat[:60]!r}: {e}"
        for v in node.values():
            if err := _schema_problems(v):
                return err
    elif isinstance(node, list):
        for v in node:
            if err := _schema_problems(v):
                return err
    return None


def _timed_pattern(validator, patrn, instance, schema):
    if not validator.is_type(instance, "string"):
        return
    try:
        if regex.search(patrn, instance, timeout=REGEX_TIMEOUT_S) is None:
            yield ValidationError(f"{instance[:80]!r} does not match {patrn!r}")
    except TimeoutError:
        yield ValidationError(f"the pattern {patrn[:60]!r} took too long to evaluate")


# Draft 2020-12 with the `pattern` keyword matched under a time limit.
SafeValidator = validators.extend(Draft202012Validator, {"pattern": _timed_pattern})


class JsonSchemaCheck(_Check):
    type: Literal["json_schema"]
    schema_: dict[str, Any] = Field(alias="schema")

    @field_validator("schema_")
    @classmethod
    def _valid_schema(cls, v: dict[str, Any]) -> dict[str, Any]:
        try:
            if len(json.dumps(v)) > MAX_SCHEMA_BYTES:
                raise ValueError(f"the JSON schema is larger than {MAX_SCHEMA_BYTES} bytes")
            Draft202012Validator.check_schema(v)
            err = _schema_problems(v)
        except SchemaError as e:
            raise ValueError(f"invalid JSON schema: {e.message}") from e
        except RecursionError:
            raise ValueError("the JSON schema is nested too deeply") from None
        if err:
            raise ValueError(err)
        return v


Check = Annotated[
    ExactCheck | ContainsCheck | NotContainsCheck | RegexCheck | JsonSchemaCheck, Field(discriminator="type")
]
CHECKS = TypeAdapter(list[Check])


def parse_checks(raw: list[Any] | None) -> list[Any]:
    """Validate a list of check specs (raises pydantic.ValidationError)."""
    return CHECKS.validate_python(raw or [])


def dump_checks(checks: list[Any]) -> list[dict[str, Any]]:
    return [c.model_dump(by_alias=True, exclude_defaults=False) for c in checks]


def _norm(s: str, case_sensitive: bool) -> str:
    s = " ".join(s.split())
    return s if case_sensitive else s.casefold()


def extract_json(text: str) -> Any:
    """The JSON value in a model answer: the whole text, a ```json fenced block, or the first object/array."""
    t = text.strip()
    try:
        return json.loads(t)
    except ValueError:
        pass
    m = regex.search(r"```(?:json)?\s*\n(.*?)```", t, regex.DOTALL, timeout=REGEX_TIMEOUT_S)
    if m:
        try:
            return json.loads(m.group(1))
        except ValueError:
            pass
    dec = json.JSONDecoder()
    for i, ch in enumerate(t):
        if ch in "{[":
            try:
                return dec.raw_decode(t, i)[0]
            except ValueError:
                continue
    raise ValueError("no JSON value found in the output")


def _result(check: Any, passed: bool, detail: str) -> dict[str, Any]:
    return {"type": check.type, "label": check.label or check.type, "passed": passed, "detail": detail[:500]}


def run_check(check: Any, output: str, expected: str) -> dict[str, Any]:
    out = output[:MAX_SCORED_CHARS]
    if isinstance(check, ExactCheck):
        want = expected if check.value is None else check.value
        ok = _norm(out, check.case_sensitive) == _norm(want, check.case_sensitive)
        return _result(check, ok, "matches" if ok else "differs from the expected text")
    if isinstance(check, ContainsCheck):
        wanted = check.values or ([expected] if expected.strip() else [])
        if not wanted:
            return _result(check, False, "nothing to look for: give values or an expected answer")
        hay = _norm(out, check.case_sensitive)
        found = [v for v in wanted if _norm(v, check.case_sensitive) in hay]
        missing = [v for v in wanted if v not in found]
        ok = bool(found) if check.mode == "any" else not missing
        detail = "found all" if not missing else f"missing: {', '.join(m[:60] for m in missing[:5])}"
        return _result(check, ok, detail)
    if isinstance(check, NotContainsCheck):
        hay = _norm(out, check.case_sensitive)
        present = [v for v in check.values if _norm(v, check.case_sensitive) in hay]
        return _result(
            check, not present, "none present" if not present else f"present: {', '.join(present[:5])}"
        )
    if isinstance(check, RegexCheck):
        try:
            flags = regex.IGNORECASE if check.ignore_case else 0
            m = regex.search(check.pattern, out, flags, timeout=REGEX_TIMEOUT_S)
        except TimeoutError:
            return _result(check, False, "the pattern took too long to evaluate")
        except regex.error as e:
            return _result(check, False, f"invalid pattern: {e}")
        return _result(check, m is not None, f"matched {m.group(0)[:80]!r}" if m else "no match")
    if isinstance(check, JsonSchemaCheck):
        try:
            value = extract_json(out)
        except (ValueError, TimeoutError) as e:
            return _result(check, False, str(e))
        try:
            err = next(iter(SafeValidator(check.schema_).iter_errors(value)), None)
        except Exception as e:  # unresolvable $ref and similar schema problems
            return _result(check, False, f"schema could not be applied: {type(e).__name__}")
        if err is None:
            return _result(check, True, "valid")
        where = "/".join(str(p) for p in err.absolute_path) or "(root)"
        return _result(check, False, f"{where}: {err.message}")
    raise TypeError(f"unknown check {check!r}")


def effective_checks(raw: list[Any] | None, expected: str) -> list[Any]:
    """The case's checks; a case with an expected answer but no checks gets an implicit `contains`."""
    checks = parse_checks(raw)
    if not checks and expected.strip():
        checks = [ContainsCheck(type="contains", label="contains expected")]
    return checks


def score_case(
    check_results: list[dict[str, Any]], judge: dict[str, Any] | None, error: str
) -> tuple[float, bool]:
    """Overall score (0..1) and pass/fail for one case."""
    if error:
        return 0.0, False
    parts = [1.0 if c["passed"] else 0.0 for c in check_results]
    passed = all(c["passed"] for c in check_results)
    if judge is not None:
        if judge.get("error"):
            parts.append(0.0)
            passed = False
        else:
            parts.append(float(judge.get("normalized", 0.0)))
            passed = passed and bool(judge.get("passed"))
    if not parts:
        return 1.0, True
    return round(sum(parts) / len(parts), 4), passed
