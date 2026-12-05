# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reboot survival check, in two phases (a reboot happens in between).

phase 1:  python -m tests.e2e.reboot_run start   -> starts a chat run, prints RUN=<id>
reboot the host
phase 2:  python -m tests.e2e.reboot_run check <run-id>  -> waits for the run, checks it, cleans up
"""

from __future__ import annotations

import sys
import time

from sqlalchemy import create_engine, text

from virelo.config import get_settings

from .test_m1_flow import DOMAIN, PW, client, make_admin, signup_and_activate


def start() -> None:
    db = create_engine(get_settings().database_owner_url)
    import pyotp

    a_email, secret = make_admin(db)
    admin = client()
    admin.post("/api/auth/login", json={"email": a_email, "password": PW})
    admin.post("/api/auth/login/mfa", json={"code": pyotp.TOTP(secret).now()})
    _, u = signup_and_activate(db, admin, "reboot")
    ws = u.get("/api/auth/me").json()["workspaces"][0]["id"]
    conv = u.post(f"/api/workspaces/{ws}/conversations", json={}).json()
    r = u.post(
        f"/api/conversations/{conv['id']}/messages",
        json={
            "content": "Use the calculate tool for 17*23, then for 2**20, then for 99999/7. "
            "Then write a 400-word explanation of each step."
        },
    )
    run_id = r.json()["run"]["id"]
    for _ in range(120):
        if u.get(f"/api/runs/{run_id}").json()["status"] == "running":
            break
        time.sleep(0.5)
    print(f"RUN={run_id}")


def check(run_id: str) -> None:
    db = create_engine(get_settings().database_owner_url)
    deadline = time.time() + 900
    status = None
    while time.time() < deadline:
        with db.begin() as c:
            status = c.execute(text("select status from runs where id = :i"), {"i": run_id}).scalar_one()
        if status in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(3)
    with db.begin() as c:
        conv = c.execute(text("select conversation_id from runs where id = :i"), {"i": run_id}).scalar_one()
        answers = c.execute(
            text("select content from messages where conversation_id = :c and role = 'assistant'"),
            {"c": conv},
        ).all()
        # start() ran in another process (before the reboot), with its own test domain: use the run owner's.
        owner = c.execute(
            text("select u.email from runs r join users u on u.id = r.created_by where r.id = :i"),
            {"i": run_id},
        ).scalar_one_or_none()
        domain = owner.split("@", 1)[1] if owner and owner.endswith(".example.com") else DOMAIN
        ids = [
            r[0]
            for r in c.execute(text("select id from users where email like :d"), {"d": f"e2e-%@{domain}"})
        ]
        c.execute(text("delete from workspaces where created_by = any(:ids)"), {"ids": ids})
        c.execute(text("delete from users where id = any(:ids)"), {"ids": ids})
        c.execute(text("delete from email_outbox where to_address like :d"), {"d": f"e2e-%@{domain}"})
    ok = status == "succeeded" and len(answers) == 1 and "391" in answers[0][0]
    print(f"status={status} answers={len(answers)} -> {'PASS' if ok else 'FAIL'}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    start() if sys.argv[1] == "start" else check(sys.argv[2])
