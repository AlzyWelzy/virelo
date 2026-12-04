# SPDX-License-Identifier: AGPL-3.0-or-later
"""Release hardening, backend side: readiness covers object storage, and model installs never stay stuck
in "queued" (no worker for the downloads queue, a failed job start, or a job that ended badly)."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError
from fastapi import HTTPException

from virelo.api.routers import admin_models, system
from virelo.inference import registry
from virelo.jobs import service
from virelo.services import storage

# ---------------------------------------------------------------------------- object storage probe


class _S3:
    def __init__(self, error: dict | None) -> None:
        self.error = error
        self.calls: list[str] = []

    def head_bucket(self, Bucket: str) -> dict:
        self.calls.append(Bucket)
        if self.error:
            raise ClientError(self.error, "HeadBucket")
        return {}


def _err(code: str, status: int) -> dict:
    return {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}


@pytest.mark.parametrize("error", [None, _err("404", 404), _err("NoSuchBucket", 404)])
async def test_storage_ping_ok_when_store_answers(monkeypatch, error):
    fake = _S3(error)
    monkeypatch.setattr(storage, "_probe_client", lambda: fake)
    await storage.ping()
    assert fake.calls


@pytest.mark.parametrize("error", [_err("403", 403), _err("InvalidAccessKeyId", 403), _err("500", 500)])
async def test_storage_ping_fails_on_bad_credentials_or_errors(monkeypatch, error):
    monkeypatch.setattr(storage, "_probe_client", lambda: _S3(error))
    with pytest.raises(ClientError):
        await storage.ping()


def _healthy_backends(monkeypatch):
    class _Sess:
        async def execute(self, _q):
            return None

    @asynccontextmanager
    async def fake_db(*_a, **_k):
        yield _Sess()

    class _Valkey:
        async def ping(self):
            return True

    async def fake_client():
        return object()

    monkeypatch.setattr(system, "db_session", fake_db)
    monkeypatch.setattr(system, "valkey", lambda: _Valkey())
    monkeypatch.setattr(system, "get_client", fake_client)


async def test_readiness_includes_storage(monkeypatch):
    _healthy_backends(monkeypatch)

    async def ok():
        return None

    monkeypatch.setattr(storage, "ping", ok)
    r = await system.ready()
    assert r.status_code == 200
    body = r.body.decode()
    assert '"storage":"ok"' in body and '"status":"ready"' in body


async def test_readiness_fails_when_storage_down(monkeypatch):
    _healthy_backends(monkeypatch)

    async def down():
        raise ConnectionError("seaweedfs unreachable")

    monkeypatch.setattr(storage, "ping", down)
    r = await system.ready()
    assert r.status_code == 503
    body = r.body.decode()
    assert '"storage":"error: ConnectionError"' in body and '"database":"ok"' in body


# ---------------------------------------------------------------------------- stale install states


@pytest.mark.parametrize(
    "status,on_disk,active,age,expect",
    [
        ("queued", False, False, 3600, "failed"),
        ("downloading", False, False, 3600, "failed"),
        ("downloading", True, False, 3600, "installed"),
        ("queued", True, False, None, "installed"),
        ("queued", False, True, 3600, None),  # a job is still queued: leave it
        ("downloading", False, True, 99999, None),  # long downloads are fine while the job runs
        ("queued", False, False, 30, None),  # just requested; the job row may not exist yet
        ("installed", False, False, 3600, None),
        ("available", True, False, 3600, None),
        ("failed", False, False, 3600, None),
    ],
)
def test_stale_install_status(status, on_disk, active, age, expect):
    out = registry.stale_install_status(status, on_disk, active, age)
    assert (out[0] if out else None) == expect
    if out and out[0] == "failed":
        assert "Start it again" in out[1]


class _Model(SimpleNamespace):
    pass


class _FakeSession:
    """Just enough of an AsyncSession for the admin install endpoint and the job hook."""

    def __init__(self, store: dict, ws_id):
        self.store, self.ws_id, self.executed = store, ws_id, []

    async def get(self, _cls, key):
        return self.store.get(key)

    async def scalar(self, _q):
        return self.ws_id

    async def execute(self, stmt):
        # Only the rollback UPDATE ... WHERE status = 'queued' goes through here.
        params = stmt.compile().params
        m = self.store.get(params["id_1"])
        if m is not None and m.status == params["status_1"]:
            m.status, m.error = params["status"], params["error"]
        self.executed.append(params)


def _patch_db(monkeypatch, module, store, ws_id=None):
    sessions: list[_FakeSession] = []

    @asynccontextmanager
    async def fake_db(*_a, **_k):
        s = _FakeSession(store, ws_id)
        sessions.append(s)
        yield s

    monkeypatch.setattr(module, "db_session", fake_db)
    return sessions


def _principal():
    return SimpleNamespace(user=SimpleNamespace(id=uuid.uuid4()))


_REQUEST = SimpleNamespace(headers={}, client=SimpleNamespace(host="127.0.0.1"))


async def _noop_audit(*_a, **_k):
    return None


async def test_install_refused_when_no_worker_serves_downloads(monkeypatch):
    store = {"m1": _Model(id="m1", status="available", error="", updated_at=None)}
    sessions = _patch_db(monkeypatch, admin_models, store, ws_id=uuid.uuid4())

    async def no_workers(queue):
        assert queue == "downloads"
        return False

    monkeypatch.setattr(admin_models, "queue_has_workers", no_workers)
    with pytest.raises(HTTPException) as e:
        await admin_models.install_model("m1", _REQUEST, _principal())
    assert e.value.status_code == 503 and "downloads" in e.value.detail
    assert store["m1"].status == "available" and not sessions


@pytest.mark.parametrize("workers", [True, None])  # None: Temporal could not tell; go ahead
async def test_install_rolls_back_when_job_cannot_start(monkeypatch, workers):
    store = {"m1": _Model(id="m1", status="failed", error="old error", updated_at=None)}
    _patch_db(monkeypatch, admin_models, store, ws_id=uuid.uuid4())
    monkeypatch.setattr(admin_models, "audit", _noop_audit)

    async def has_workers(_q):
        return workers

    async def broken_create_job(*_a, **_k):
        assert store["m1"].status == "queued"  # marked before the job, so a 409 guards double installs
        raise HTTPException(503, "The job system is unavailable right now; try again shortly.")

    monkeypatch.setattr(admin_models, "queue_has_workers", has_workers)
    monkeypatch.setattr(admin_models, "create_job", broken_create_job)
    with pytest.raises(HTTPException) as e:
        await admin_models.install_model("m1", _REQUEST, _principal())
    assert e.value.status_code == 503
    assert (store["m1"].status, store["m1"].error) == ("failed", "old error")


async def test_install_success_leaves_model_queued(monkeypatch):
    store = {"m1": _Model(id="m1", status="available", error="", updated_at=None)}
    _patch_db(monkeypatch, admin_models, store, ws_id=uuid.uuid4())
    monkeypatch.setattr(admin_models, "audit", _noop_audit)

    async def has_workers(_q):
        return True

    job = SimpleNamespace()

    async def create_job(_user, _ws, kind, payload, priority):
        assert kind == "models.install" and payload == {"model_id": "m1"}
        return job

    monkeypatch.setattr(admin_models, "queue_has_workers", has_workers)
    monkeypatch.setattr(admin_models, "create_job", create_job)
    monkeypatch.setattr(admin_models, "job_out", lambda j: {"job": j is job})
    assert await admin_models.install_model("m1", _REQUEST, _principal()) == {"job": True}
    assert store["m1"].status == "queued"


async def test_install_conflict_when_already_installing(monkeypatch):
    store = {"m1": _Model(id="m1", status="downloading", error="", updated_at=None)}
    _patch_db(monkeypatch, admin_models, store, ws_id=uuid.uuid4())

    async def has_workers(_q):
        return True

    monkeypatch.setattr(admin_models, "queue_has_workers", has_workers)
    with pytest.raises(HTTPException) as e:
        await admin_models.install_model("m1", _REQUEST, _principal())
    assert e.value.status_code == 409


@pytest.mark.parametrize(
    "status,on_disk,expect",
    [
        ("queued", False, ("failed", "Install cancelled")),
        ("downloading", True, ("installed", "")),
        ("failed", False, ("failed", "download error")),  # the handler already recorded why
    ],
)
async def test_install_job_unsuccessful_hook(monkeypatch, status, on_disk, expect):
    store = {
        "m1": _Model(
            id="m1", repo="org/m1", status=status, error="download error" if status == "failed" else ""
        )
    }
    _patch_db(monkeypatch, registry, store)
    monkeypatch.setattr(registry, "installed_info", lambda _repo: {} if on_disk else None)
    await registry._install_unsuccessful(registry.InstallIn(model_id="m1"), "cancelled", "")
    assert (store["m1"].status, store["m1"].error) == expect


async def test_models_install_kind_has_cleanup_hook():
    from virelo.jobs.base import KINDS

    assert KINDS["models.install"].queue == admin_models.INSTALL_QUEUE
    assert KINDS["models.install"].on_unsuccessful is registry._install_unsuccessful


# ---------------------------------------------------------------------------- queue worker probe


async def test_queue_has_workers(monkeypatch):
    seen = {}

    class _WS:
        def __init__(self, pollers):
            self.pollers = pollers

        async def describe_task_queue(self, req):
            seen["queue"], seen["type"] = req.task_queue.name, req.task_queue_type
            return SimpleNamespace(pollers=self.pollers)

    import virelo.temporal_client as tc

    for pollers, expect in (([object()], True), ([], False)):

        async def get_client(p=pollers):
            return SimpleNamespace(namespace="virelo", workflow_service=_WS(p))

        monkeypatch.setattr(tc, "get_client", get_client)
        assert await service.queue_has_workers("downloads") is expect
    assert seen["queue"] == "downloads" and seen["type"] == 2  # TASK_QUEUE_TYPE_ACTIVITY

    async def unreachable():
        raise RuntimeError("temporal down")

    monkeypatch.setattr(tc, "get_client", unreachable)
    assert await service.queue_has_workers("downloads") is None


def test_stale_grace_is_short():
    # The grace only covers the gap between marking "queued" and inserting the job row.
    assert timedelta(seconds=registry.STALE_GRACE_S) <= timedelta(minutes=5)
