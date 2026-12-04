# SPDX-License-Identifier: AGPL-3.0-or-later
from __future__ import annotations

import csv
import io
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from virelo.api.routers.admin_ops import csv_cell, usage_csv
from virelo.jobs.service import DEFAULT_QUOTAS
from virelo.services import quotas as Q


def test_merge_precedence():
    eff = Q.merge({"max_concurrent_jobs": 8, "max_storage_gb": 100}, {"max_storage_gb": 5, "unknown": 1})
    assert eff["max_concurrent_jobs"] == 8  # installation default
    assert eff["max_storage_gb"] == 5  # per-user override wins
    assert eff["images_per_day"] == DEFAULT_QUOTAS["images_per_day"]  # built-in
    assert "unknown" not in eff
    assert eff["daily_tokens"] is None  # unlimited by default


def test_null_falls_through():
    eff = Q.merge({"max_workspaces": 3}, {"max_workspaces": None})
    assert eff["max_workspaces"] == 3


def test_builtin_covers_every_key():
    assert set(Q.builtin_defaults()) == set(Q.QUOTA_KEYS)


def test_quota_values_validation():
    assert Q.QuotaValues(max_concurrent_jobs=2).max_concurrent_jobs == 2
    with pytest.raises(ValidationError):
        Q.QuotaValues(max_concurrent_jobs=-1)
    with pytest.raises(ValidationError):
        Q.QuotaValues(max_workspaces=5000)


async def test_effective_quotas_reads_setting(monkeypatch):
    async def fake_get_setting(s, key):
        assert key == Q.SETTING_KEY
        return {"documents_per_day": 10, "bogus": 1}, {}

    monkeypatch.setattr(Q, "get_setting", fake_get_setting)
    eff = await Q.effective_quotas(None, SimpleNamespace(quotas={"images_per_day": 1}))
    assert eff["documents_per_day"] == 10 and eff["images_per_day"] == 1 and "bogus" not in eff


def test_csv_formula_injection_neutralised():
    assert csv_cell('=HYPERLINK("http://x")') == '\'=HYPERLINK("http://x")'
    assert csv_cell("@sum") == "'@sum" and csv_cell("+1") == "'+1" and csv_cell("-2") == "'-2"
    assert csv_cell("alice@example.org") == "alice@example.org"
    assert csv_cell(-3.5) == -3.5  # numbers untouched


def test_usage_csv():
    body = usage_csv(
        {"group": "user"}, [("2026-12-01", "=evil", "id1", "llm_tokens", "tokens", 1200.0, 0.0, 3)]
    )
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[0] == ["day", "user", "user_id", "kind", "unit", "quantity", "gpu_seconds", "events"]
    assert rows[1][1] == "'=evil" and rows[1][5] == "1200.0"
