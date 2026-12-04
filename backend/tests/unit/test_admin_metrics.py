# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

from virelo.api.routers.evals import side_by_side
from virelo.evals import metrics as M


def r(case: str, passed: bool, score: float, **kw):
    return {
        "case_id": case,
        "seq": int(case[-1]),
        "input": f"q{case}",
        "expected": "",
        "passed": passed,
        "score": score,
        "latency_s": kw.get("latency", 1.0),
        "checks": kw.get("checks", [{"label": "contains", "type": "contains", "passed": passed}]),
        "judge": kw.get("judge"),
        "tags": kw.get("tags", []),
        "usage": kw.get("usage", {"input_tokens": 10, "output_tokens": 5}),
        "error": kw.get("error", ""),
        "output": "out",
    }


def test_aggregate():
    rows = [
        r("c1", True, 1.0, tags=["math"], latency=1.0, judge={"score": 5, "injection_suspected": False}),
        r(
            "c2",
            False,
            0.0,
            tags=["math", "hard"],
            latency=3.0,
            judge={"score": 2, "injection_suspected": True},
        ),
        r("c3", True, 1.0, latency=2.0, checks=[]),
        r("c4", False, 0.0, error="Timed out", checks=[]),
    ]
    m = M.aggregate(rows)
    assert m["cases"] == 4 and m["passed"] == 2 and m["errors"] == 1 and m["unscored"] == 1
    assert m["pass_rate"] == 0.5 and m["mean_score"] == 0.5
    assert m["checks"]["contains"] == {"passed": 1, "total": 2, "rate": 0.5}
    assert m["tags"]["math"] == {"cases": 2, "passed": 1, "pass_rate": 0.5}
    assert m["judge"] == {"cases": 2, "mean": 3.5, "injection_suspected": 1}
    assert m["latency_s"]["max"] == 3.0 and m["tokens"] == {"input": 40, "output": 20}


def test_aggregate_empty():
    assert M.aggregate([])["pass_rate"] == 0.0


def test_compare_and_regression():
    base = [r("c1", True, 1.0), r("c2", False, 0.0), r("c3", True, 1.0)]
    new = [r("c1", True, 1.0), r("c2", True, 1.0), r("c3", False, 0.0), r("c4", True, 1.0)]
    cmp = M.compare(base, new)
    assert cmp["newly_failing"] == ["c3"] and cmp["newly_passing"] == ["c2"]
    assert cmp["matched"] == 3 and cmp["only_in_run"] == 1 and cmp["only_in_baseline"] == 0
    assert M.is_regression(M.aggregate(base), M.aggregate(new), cmp)


def test_no_regression_when_everything_holds():
    base = [r("c1", True, 0.8), r("c2", False, 0.2)]
    new = [r("c1", True, 0.8), r("c2", False, 0.2)]
    assert not M.is_regression(M.aggregate(base), M.aggregate(new), M.compare(base, new))


def test_regression_on_score_drop_without_flips():
    base = [r("c1", True, 1.0), r("c2", True, 1.0)]
    new = [r("c1", True, 0.8), r("c2", True, 0.8)]
    cmp = M.compare(base, new)
    assert cmp["newly_failing"] == [] and M.is_regression(M.aggregate(base), M.aggregate(new), cmp)


def test_side_by_side_rows():
    base = [r("c1", True, 1.0), r("c2", False, 0.0)]
    new = [r("c1", False, 0.0), r("c3", True, 1.0)]
    out = side_by_side(base, new)
    changes = {row["case_id"]: row["change"] for row in out["rows"]}
    assert changes == {"c1": "newly_failing", "c2": "only_a", "c3": "only_b"}
    c1 = next(row for row in out["rows"] if row["case_id"] == "c1")
    assert c1["a"]["passed"] and not c1["b"]["passed"]
    assert out["metrics_a"]["cases"] == 2 and out["comparison"]["newly_failing"] == ["c1"]
