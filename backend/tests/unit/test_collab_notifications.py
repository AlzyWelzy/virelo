# SPDX-License-Identifier: AGPL-3.0-or-later
"""Notification preferences and email formatting."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from virelo.collab import notifications as n
from virelo.db.models_collab import Notification


def test_defaults_job_finished_is_opt_in():
    d = n.default_prefs()
    assert d["job_finished"] == {"in_app": False, "email": False}
    assert d["mention"] == {"in_app": True, "email": True}
    assert set(d) == set(n.TYPES)


def test_merge_prefs_ignores_unknown_and_bad_values():
    merged = n.merge_prefs(
        {
            "mention": {"email": False},
            "bogus": {"in_app": True},
            "job_finished": {"in_app": "yes", "email": True},
        }
    )
    assert merged["mention"] == {"in_app": True, "email": False}
    assert merged["job_finished"] == {"in_app": False, "email": True}
    assert "bogus" not in merged


def _note(title: str, minutes: int, link: str = "/c/1") -> Notification:
    return Notification(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        type="mention",
        title=title,
        body="body of " + title,
        link=link,
        data={},
        created_at=datetime.now(UTC) - timedelta(minutes=minutes),
    )


def test_single_email_has_absolute_links():
    subject, body = n.single_email(_note("Ana mentioned you", 1), "https://v.example.org/")
    assert subject == "Virelo: Ana mentioned you"
    assert "https://v.example.org/c/1" in body
    assert "https://v.example.org/settings#notifications" in body


def test_digest_newest_first_and_truncated():
    items = [_note(f"n{i}", i) for i in range(30)]
    subject, body = n.digest_email(items, "https://v.example.org", limit=5)
    assert subject == "Virelo: 30 new notifications"
    assert body.index("n0") < body.index("n1") < body.index("n4")
    assert "n10" not in body and "…and 25 more" in body


def test_digest_of_one_is_a_single_email():
    subject, _ = n.digest_email([_note("only", 0)], "https://v.example.org")
    assert subject == "Virelo: only"


def test_notification_out_hides_internal_flag():
    note = _note("x", 0)
    note.data = {"hidden": True, "job_id": "j"}
    out = n.notification_out(note)
    assert out["data"] == {"job_id": "j"} and out["read"] is False


def test_job_links():
    ws = uuid.uuid4()
    assert n.job_link("knowledge.ingest", ws) == f"/w/{ws}/knowledge"
    assert n.job_link("workspace.export", ws) == f"/w/{ws}/settings#data"
    assert n.job_link("image.generate", ws) == f"/w/{ws}/files"
