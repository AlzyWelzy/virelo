# SPDX-License-Identifier: AGPL-3.0-or-later
"""The `virelo` command line, against the fake API."""

from __future__ import annotations

import json

import httpx
import pytest
import typer
from conftest import BASE, KEY, WS
from test_client import _chat_routes
from typer.testing import CliRunner

from virelo import cli
from virelo.client import Client

runner = CliRunner()


@pytest.fixture
def wired(api, monkeypatch):
    """Make every Client the CLI creates talk to the fake API."""

    class Wired(Client):
        def __init__(self, base_url=None, api_key=None, **kw):
            kw["transport"] = httpx.MockTransport(api)
            super().__init__(base_url, api_key, **kw)
            self._sleep = lambda s: None

    monkeypatch.setattr(cli, "Client", Wired)
    cli.STATE.client = None
    yield api
    cli.STATE.client = None


def invoke(*args, input=None):
    return runner.invoke(cli.app, ["--base-url", BASE, "--api-key", KEY, *args], input=input)


def test_configure_verifies_and_saves(wired, tmp_path):
    wired.on(
        "GET",
        "/api/auth/me",
        {"user": {"id": "u", "email": "a@example.com"}, "workspaces": [{"id": WS, "name": "Main", "role": "owner"}]},
    )
    r = runner.invoke(cli.app, ["configure", "--base-url", "https://virelo.test/api/", "--api-key", "vk_saved"])
    assert r.exit_code == 0, r.output
    assert "Signed in as a@example.com" in r.output
    from virelo._core import config_path

    cfg = json.loads(config_path().read_text())
    assert cfg == {"base_url": "https://virelo.test", "api_key": "vk_saved", "api_key_store": "file"}
    r = runner.invoke(cli.app, ["configure", "--base-url", BASE, "--api-key", "nope", "--no-verify"])
    assert r.exit_code == 1 and "start with vk_" in r.output


def test_workspaces_table_and_json(wired):
    r = invoke("workspaces")
    assert r.exit_code == 0 and "Main" in r.output and "owner" in r.output
    r = invoke("workspaces", "--json")
    assert json.loads(r.output)[0]["id"] == WS


def test_chat_streams_text(wired):
    _chat_routes(wired)
    r = invoke("chat", "Say", "hello")
    assert r.exit_code == 0, r.output
    assert "Hello" in r.stdout
    assert "[tool] calculate" in r.stderr and "conversation conv-1" in r.stderr
    assert wired.json_of(wired.last("POST", "/messages$")) == {"content": "Say hello"}


def test_chat_failure_exit_code(wired):
    _chat_routes(wired)
    failed = {"id": "run-1", "status": "failed", "error": "model unavailable"}
    wired.on(
        "GET",
        "/api/runs/run-1/events",
        lambda req, m: httpx.Response(200, content=f"data: {json.dumps({'type': 'done', 'run': failed})}\n\n".encode()),
    )
    r = invoke("chat", "hi")
    assert r.exit_code == 1 and "model unavailable" in r.stderr


def test_search_output(wired):
    wired.on(
        "POST",
        f"/api/workspaces/{WS}/knowledge/search",
        {
            "query": "q",
            "results": [
                {
                    "chunk_id": 1,
                    "document_id": "d",
                    "document_title": "Fleet",
                    "collection_id": "c",
                    "text": "launched in 1987",
                    "score": 0.91,
                    "citation": "Fleet (page 1)",
                    "source_url": "https://e.org",
                }
            ],
        },
    )
    r = invoke("search", "when", "launched", "-k", "2")
    assert r.exit_code == 0 and "[1] Fleet (page 1)" in r.output and "1987" in r.output
    assert wired.json_of(wired.requests[-1])["query"] == "when launched"


def test_jobs_list_wait_and_exit_codes(wired):
    wired.on(
        "GET",
        f"/api/workspaces/{WS}/jobs",
        [{"id": "j1", "kind": "knowledge.ingest", "status": "running", "progress": 0.5}],
    )
    r = invoke("jobs", "list")
    assert r.exit_code == 0 and "j1" in r.output and "50%" in r.output
    wired.on("GET", "/api/jobs/j1", {"id": "j1", "status": "succeeded", "progress": 1.0})
    r = invoke("jobs", "wait", "j1")
    assert r.exit_code == 0 and "succeeded" in r.output
    wired.on("GET", "/api/jobs/j2", {"id": "j2", "status": "failed", "error": "boom"})
    r = invoke("jobs", "wait", "j2")
    assert r.exit_code == 1 and "boom" in r.output
    wired.on("GET", "/api/jobs/j3", {"id": "j3", "status": "running"})
    r = invoke("jobs", "wait", "j3", "--timeout", "0")
    assert r.exit_code == 3


def test_upload_into_collection(wired, tmp_path):
    f = tmp_path / "notes.md"
    f.write_text("# hi")
    wired.on(
        "POST",
        f"/api/workspaces/{WS}/assets",
        lambda r, m: httpx.Response(201, json={"id": "a1", "name": "notes.md", "size_bytes": 4, "kind": "document"}),
    )
    wired.on(
        "POST",
        "/api/knowledge/col/documents",
        lambda r, m: httpx.Response(
            201, json={"id": "d1", "status": "pending", "job_id": "j1", **json.loads(r.content)}
        ),
    )
    wired.on("GET", "/api/jobs/j1", {"id": "j1", "status": "succeeded"})
    r = invoke("upload", str(f), "--collection", "col", "--wait", "--json")
    assert r.exit_code == 0, r.output
    out = json.loads(r.stdout)
    assert (
        out[0]["asset"]["id"] == "a1"
        and out[0]["document"]["asset_id"] == "a1"
        and out[0]["job"]["status"] == "succeeded"
    )


def test_errors_are_readable(wired):
    wired.on("GET", "/api/jobs/x", lambda r, m: httpx.Response(404, json={"detail": "Not found"}))
    r = invoke("jobs", "get", "x")
    assert r.exit_code == 1 and "Error: Not found (HTTP 404)" in r.stderr


def test_model_list_is_tried_again_after_a_timeout(monkeypatch):
    calls = []

    def get(url, **kw):
        calls.append(url)
        if len(calls) < 3:
            raise httpx.ReadTimeout("The read operation timed out")
        return httpx.Response(200, json={"data": [{"id": "virelo-coder"}]})

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr("time.sleep", lambda s: None)
    assert [m["id"] for m in cli._gateway_models(BASE, KEY)] == ["virelo-coder"] and len(calls) == 3
    calls.clear()

    def down(url, **kw):
        calls.append(url)
        raise httpx.ConnectTimeout("timed out")

    monkeypatch.setattr(httpx, "get", down)
    with pytest.raises(typer.Exit):
        cli._gateway_models(BASE, KEY)
    assert len(calls) == 3


def test_virelo_test_tries_the_chat_again_when_the_connection_never_opened(monkeypatch, tmp_path):
    monkeypatch.setenv("VIRELO_CONFIG", str(tmp_path / "c.json"))
    monkeypatch.setenv("VIRELO_BASE_URL", BASE)
    monkeypatch.setenv("VIRELO_INFERENCE_KEY", "vk_models")
    posts = []

    def get(url, **kw):
        return httpx.Response(200, json={"data": [{"id": "virelo-coder"}]})

    def post(url, **kw):
        posts.append(url)
        if len(posts) == 1:
            raise httpx.ConnectTimeout("_ssl.c:994: The handshake operation timed out")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ready"}}]})

    monkeypatch.setattr(httpx, "get", get)
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr("time.sleep", lambda s: None)
    r = CliRunner().invoke(cli.app, ["test", "--model", "virelo-coder"])
    assert "virelo-coder answered in" in r.output and len(posts) == 2, r.output
