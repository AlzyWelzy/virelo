# SPDX-License-Identifier: AGPL-3.0-or-later
"""Aggregate metrics for an evaluation run, run-to-run comparison and the regression flag. Pure functions."""

from __future__ import annotations

from typing import Any

# A run is flagged as a regression against its baseline when a case that passed now fails, or when the pass
# rate or mean score drops by more than this (absolute, 0..1).
REGRESSION_TOLERANCE = 0.05


def _pct(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    i = min(len(sorted_vals) - 1, max(0, round(q * (len(sorted_vals) - 1))))
    return round(sorted_vals[i], 3)


def aggregate(results: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(results)
    passed = sum(1 for r in results if r.get("passed"))
    errors = sum(1 for r in results if r.get("error"))
    lat = sorted(float(r.get("latency_s") or 0) for r in results)
    checks: dict[str, dict[str, Any]] = {}
    tags: dict[str, dict[str, Any]] = {}
    judge_scores: list[int] = []
    flags = 0
    tin = tout = 0
    unscored = 0
    for r in results:
        cr = r.get("checks") or []
        j = r.get("judge")
        if not cr and j is None and not r.get("error"):
            unscored += 1
        for c in cr:
            key = c.get("label") or c.get("type", "check")
            e = checks.setdefault(key, {"passed": 0, "total": 0})
            e["total"] += 1
            e["passed"] += 1 if c.get("passed") else 0
        if isinstance(j, dict):
            if isinstance(j.get("score"), int):
                judge_scores.append(j["score"])
            if j.get("injection_suspected"):
                flags += 1
        for t in r.get("tags") or []:
            e = tags.setdefault(str(t), {"cases": 0, "passed": 0})
            e["cases"] += 1
            e["passed"] += 1 if r.get("passed") else 0
        u = r.get("usage") or {}
        tin += int(u.get("input_tokens") or 0)
        tout += int(u.get("output_tokens") or 0)
    for e in checks.values():
        e["rate"] = round(e["passed"] / e["total"], 4) if e["total"] else 0.0
    for e in tags.values():
        e["pass_rate"] = round(e["passed"] / e["cases"], 4) if e["cases"] else 0.0
    return {
        "cases": n,
        "passed": passed,
        "failed": n - passed,
        "errors": errors,
        "unscored": unscored,
        "pass_rate": round(passed / n, 4) if n else 0.0,
        "mean_score": round(sum(float(r.get("score") or 0) for r in results) / n, 4) if n else 0.0,
        "judge": {
            "cases": len(judge_scores),
            "mean": round(sum(judge_scores) / len(judge_scores), 3) if judge_scores else None,
            "injection_suspected": flags,
        },
        "checks": checks,
        "tags": tags,
        "latency_s": {
            "mean": round(sum(lat) / n, 3) if n else 0.0,
            "p50": _pct(lat, 0.5),
            "p95": _pct(lat, 0.95),
            "max": round(lat[-1], 3) if lat else 0.0,
        },
        "tokens": {"input": tin, "output": tout},
    }


def compare(base: list[dict[str, Any]], new: list[dict[str, Any]]) -> dict[str, Any]:
    """Case-by-case comparison of two runs over the same dataset (cases matched by case_id)."""
    b = {str(r["case_id"]): r for r in base if r.get("case_id")}
    n = {str(r["case_id"]): r for r in new if r.get("case_id")}
    common = [k for k in n if k in b]
    newly_failing = [k for k in common if b[k].get("passed") and not n[k].get("passed")]
    newly_passing = [k for k in common if not b[k].get("passed") and n[k].get("passed")]
    deltas = [float(n[k].get("score") or 0) - float(b[k].get("score") or 0) for k in common]
    return {
        "matched": len(common),
        "only_in_baseline": len([k for k in b if k not in n]),
        "only_in_run": len([k for k in n if k not in b]),
        "newly_failing": newly_failing,
        "newly_passing": newly_passing,
        "mean_score_delta": round(sum(deltas) / len(deltas), 4) if deltas else 0.0,
    }


def is_regression(
    base_metrics: dict[str, Any], new_metrics: dict[str, Any], comparison: dict[str, Any]
) -> bool:
    if comparison.get("newly_failing"):
        return True
    for key in ("pass_rate", "mean_score"):
        if float(new_metrics.get(key) or 0) < float(base_metrics.get(key) or 0) - REGRESSION_TOLERANCE:
            return True
    return False
