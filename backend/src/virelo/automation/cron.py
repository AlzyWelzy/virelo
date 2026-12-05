# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validation of the five-field cron expressions used by schedule triggers.

Temporal Schedules do the actual scheduling; this module only checks an expression before it is saved, so
the editor can show a clear error, and enforces the minimum interval between runs.
"""

from __future__ import annotations

import itertools
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MACROS = {
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
    "@monthly": "0 0 1 * *",
    "@weekly": "0 0 * * 0",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@hourly": "0 * * * *",
}
_MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1
    )
}
_DAYS = {d: i for i, d in enumerate(["sun", "mon", "tue", "wed", "thu", "fri", "sat"])}
FIELDS = (
    ("minute", 0, 59, {}),
    ("hour", 0, 23, {}),
    ("day of month", 1, 31, {}),
    ("month", 1, 12, _MONTHS),
    ("day of week", 0, 7, _DAYS),
)


class CronError(ValueError):
    pass


def _value(tok: str, lo: int, hi: int, names: dict[str, int], field: str) -> int:
    t = tok.lower()
    if t in names:
        return names[t]
    if not (t.isascii() and t.isdigit()):  # "²".isdigit() is True, but int("²") fails
        raise CronError(f"Invalid {field} value {tok!r}.")
    v = int(t)
    if not lo <= v <= hi:
        raise CronError(f"{field.capitalize()} must be between {lo} and {hi}, got {v}.")
    return v


def _field(spec: str, lo: int, hi: int, names: dict[str, int], field: str) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        if not part:
            raise CronError(f"Empty item in the {field} field.")
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            if not (step_s.isascii() and step_s.isdigit()) or int(step_s) < 1:
                raise CronError(f"Invalid step in the {field} field.")
            step = int(step_s)
        if part in ("*", "?"):
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = _value(a, lo, hi, names, field), _value(b, lo, hi, names, field)
            if start > end:
                raise CronError(f"Range {part!r} in the {field} field runs backwards.")
        else:
            start = _value(part, lo, hi, names, field)
            end = hi if step > 1 else start
        out.update(range(start, end + 1, step))
    return out


def parse(expr: str) -> list[set[int]]:
    e = " ".join(expr.split())
    e = MACROS.get(e.lower(), e)
    parts = e.split(" ")
    if len(parts) != 5:
        raise CronError("Use five fields: minute hour day-of-month month day-of-week (e.g. '0 7 * * 1-5').")
    sets = [_field(p, lo, hi, names, name) for p, (name, lo, hi, names) in zip(parts, FIELDS, strict=True)]
    if 7 in sets[4]:
        sets[4].discard(7)
        sets[4].add(0)
    return sets


def min_gap_minutes(sets: list[set[int]]) -> int:
    """Smallest gap between two firings within a day (minutes); hours and minutes only, which is where
    too-frequent schedules come from."""
    times = sorted(h * 60 + m for h in sets[1] for m in sets[0])
    if len(times) < 2:
        return 24 * 60
    gaps = [b - a for a, b in itertools.pairwise(times)]
    gaps.append(times[0] + 24 * 60 - times[-1])
    return min(gaps)


def validate(expr: str, timezone: str, min_interval_minutes: int) -> str | None:
    """An error message for the editor, or None if the schedule is acceptable."""
    try:
        sets = parse(expr)
    except CronError as e:
        return str(e)
    if min_gap_minutes(sets) < min_interval_minutes:
        return f"Schedules may run at most every {min_interval_minutes} minutes on this installation."
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError):
        return f"Unknown time zone {timezone!r}. Use an IANA name such as 'Europe/Berlin' or 'UTC'."
    return None


def normalise(expr: str) -> str:
    e = " ".join(expr.split())
    return MACROS.get(e.lower(), e)
