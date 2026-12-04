# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cron validation for schedule triggers."""

from __future__ import annotations

import pytest

from virelo.automation.cron import CronError, min_gap_minutes, normalise, parse, validate


def test_parse_fields():
    sets = parse("0 7 * * 1-5")
    assert sets[0] == {0} and sets[1] == {7} and sets[4] == {1, 2, 3, 4, 5}
    assert parse("*/15 * * * *")[0] == {0, 15, 30, 45}
    assert parse("0 0 1 jan,jul sun")[3] == {1, 7}
    assert parse("0 0 * * 7")[4] == {0}
    assert parse("@daily") == parse("0 0 * * *")
    assert parse("  0   7 * *  *  ") == parse("0 7 * * *")
    assert parse("5/20 * * * *")[0] == {5, 25, 45}


@pytest.mark.parametrize(
    "expr",
    [
        "",
        "* * * *",
        "60 * * * *",
        "0 24 * * *",
        "0 0 0 * *",
        "5-1 * * * *",
        "*/0 * * * *",
        "x * * * *",
        "1,,2 * * * *",
    ],
)
def test_parse_rejects(expr):
    with pytest.raises(CronError):
        parse(expr)


def test_min_gap():
    assert min_gap_minutes(parse("*/5 * * * *")) == 5
    assert min_gap_minutes(parse("0 7 * * *")) == 24 * 60
    assert min_gap_minutes(parse("0 23 * * *")) == 24 * 60
    assert min_gap_minutes(parse("0,1 9 * * *")) == 1
    assert min_gap_minutes(parse("0 0,12 * * *")) == 12 * 60


def test_validate():
    assert validate("0 7 * * 1-5", "Europe/Berlin", 5) is None
    assert "five fields" in (validate("0 7 * *", "UTC", 5) or "")
    assert "at most every 5 minutes" in (validate("* * * * *", "UTC", 5) or "")
    assert validate("*/5 * * * *", "UTC", 5) is None
    assert "time zone" in (validate("0 7 * * *", "Mars/Olympus", 5) or "")
    assert "time zone" in (validate("0 7 * * *", "../../etc/passwd", 5) or "")


def test_normalise():
    assert normalise("@hourly") == "0 * * * *"
    assert normalise(" 0  7 * * * ") == "0 7 * * *"
