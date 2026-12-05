# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run with: python3 -m pytest -q services/comfyui/tests (no dependencies)."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from idle_free import newest_mtime, should_free

IDLE = 15 * 60


def test_frees_after_idle_period():
    assert should_free(now=2000, last_activity=1000, last_free=0, idle_s=IDLE, busy=False)


def test_waits_until_idle_long_enough():
    assert not should_free(now=1000 + IDLE - 1, last_activity=1000, last_free=0, idle_s=IDLE, busy=False)


def test_never_while_a_job_runs_or_waits():
    assert not should_free(now=5000, last_activity=1000, last_free=0, idle_s=IDLE, busy=True)


def test_only_once_per_idle_period():
    # Freed at 2000 after activity at 1000: nothing new since, so no second release.
    assert not should_free(now=9000, last_activity=1000, last_free=2000, idle_s=IDLE, busy=False)


def test_zero_switches_it_off():
    assert not should_free(now=10**9, last_activity=1000, last_free=0, idle_s=0, busy=False)


def test_newest_mtime_sees_files_and_ignores_missing_dirs(tmp_path):
    (tmp_path / "out").mkdir()
    f = tmp_path / "out" / "image.png"
    f.write_bytes(b"x")
    os.utime(f, (1234, 1234))
    assert newest_mtime((str(tmp_path / "out"), str(tmp_path / "missing"))) == 1234
