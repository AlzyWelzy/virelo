# SPDX-License-Identifier: AGPL-3.0-or-later
"""Community Hub: export sanitising, the security review of items, trust and the import policy."""

from __future__ import annotations

import dataclasses
import json
import uuid
from types import SimpleNamespace

import pytest

from virelo.hub import content
from virelo.hub import manifest as M
from virelo.hub.archive import build_package, read_package
from virelo.hub.policy import HubPolicy, policy_problems
from virelo.hub.signing import new_keypair, sign_manifest

GRAPH = {
    "nodes": [
        {"id": "start", "type": "trigger.manual", "config": {}},
        {
            "id": "call",
            "type": "http.request",
            "config": {
                "method": "POST",
                "url": "https://api.example.com/v1/items",
                "headers": {"Authorization": "Bearer sk-live-123", "X-Api-Key": "{{ secrets.EXAMPLE_KEY }}"},
                "body": "{}",
            },
        },
        {"id": "page", "type": "tool.fetch_url", "config": {"url": "{{ input.url }}"}},
        {"id": "hook", "type": "http.request", "config": {"url": "https://user:pw@hooks.example.net/x"}},
        {
            "id": "mail",
            "type": "email.send",
            "config": {"to": ["me", "boss@example.com"], "subject": "s", "body": "b"},
        },
        {"id": "store", "type": "transform", "config": {"template": "x", "password": "hunter2"}},
    ],
    "edges": [
        {"id": "e1", "source": "start", "target": "call"},
        {"id": "e2", "source": "call", "target": "page"},
        {"id": "e3", "source": "page", "target": "hook"},
        {"id": "e4", "source": "hook", "target": "mail"},
        {"id": "e5", "source": "mail", "target": "store"},
    ],
}


def test_sanitise_graph_removes_credentials_and_personal_data():
    clean, warnings, introduced = content.sanitise_graph(GRAPH)
    call = next(n for n in clean["nodes"] if n["id"] == "call")
    assert call["config"]["headers"]["Authorization"] == "{{ secrets.CALL_AUTHORIZATION }}"
    assert call["config"]["headers"]["X-Api-Key"] == "{{ secrets.EXAMPLE_KEY }}"  # already a reference
    assert introduced == ["CALL_AUTHORIZATION"]
    hook = next(n for n in clean["nodes"] if n["id"] == "hook")
    assert hook["config"]["url"] == "https://hooks.example.net/x"
    mail = next(n for n in clean["nodes"] if n["id"] == "mail")
    assert mail["config"]["to"] == ["me"]
    store = next(n for n in clean["nodes"] if n["id"] == "store")
    assert store["config"]["password"] == ""
    assert "sk-live-123" not in json.dumps(clean) and "hunter2" not in json.dumps(clean)
    assert "boss@example.com" not in json.dumps(clean) and "pw@" not in json.dumps(clean)
    assert len(warnings) == 4
    assert GRAPH["nodes"][1]["config"]["headers"]["Authorization"] == "Bearer sk-live-123"  # input untouched


def test_secret_refs_and_network_hosts():
    clean, _, _ = content.sanitise_graph(GRAPH)
    assert content.secret_refs(clean) == ["CALL_AUTHORIZATION", "EXAMPLE_KEY"]
    assert content.secret_refs({"nodes": [{"config": {"b": "{{ secrets['OTHER'] }}"}}]}) == ["OTHER"]
    assert content.network_hosts(clean) == ["api.example.com", "(computed URL)", "hooks.example.net"]


def test_tool_sensitivity():
    assert not content.tool_sensitive("calculate")
    assert not content.tool_sensitive("web_search")
    assert content.tool_sensitive("http_request")  # high risk in the registry
    assert content.tool_sensitive("write_file") and content.tool_sensitive("run_command")
    assert content.tool_sensitive("git_commit")
    assert not content.tool_sensitive("read_file")
    assert content.tool_sensitive("create_image")  # media generation, even where it is not installed
    assert content.tool_sensitive("no_such_tool")  # unknown: never granted silently


def _pkg(items: dict[tuple[str, str], dict], extra_files: dict[str, bytes] | None = None, signer=None):
    contents, files = [], dict(extra_files or {})
    for (kind, key), body in items.items():
        path = f"items/{M.KIND_DIRS[kind]}/{key}.json"
        contents.append({"kind": kind, "key": key, "name": body.get("name", key), "path": path})
        files[path] = json.dumps(body).encode()
    m = {
        "format": M.FORMAT,
        "name": "test-pack",
        "version": "1.0.0",
        "licence": "Apache-2.0",
        "author": "Tester",
        "kinds": sorted({k for k, _ in items}, key=M.KINDS.index),
        "contents": contents,
    }
    data, _ = build_package(m, files, signer)
    return read_package(data)


def test_agent_review_flags_sensitive_and_unknown_tools():
    agent = {
        "name": "Ops",
        "slug": "ops",
        "tools": ["calculate", "http_request", "run_command", "teleport"],
        "knowledge": ["handbook"],
    }
    pkg = _pkg({("agent", "ops"): agent})
    it, errs = M.validate_item("agent", agent)
    assert not errs
    errors, warnings, review = content._check_item("agent", it, pkg, "ops")
    assert not errors
    assert review["sensitive_tools"] == ["http_request", "run_command"]
    assert review["dropped_tools"] == ["teleport"]
    assert any("teleport" in w for w in warnings)
    assert any("handbook" in w for w in warnings)  # refers to a knowledge item not in the package
    reserved = {**agent, "slug": "researcher"}
    _, w2, _ = content._check_item("agent", M.validate_item("agent", reserved)[0], pkg, "ops")
    assert any("can't be used" in w for w in w2)


def test_automation_review():
    item = {"name": "Digest", "graph": GRAPH, "secrets": []}
    pkg = _pkg({("automation", "digest"): item})
    errors, warnings, review = content._check_item(
        "automation", M.validate_item("automation", item)[0], pkg, "d"
    )
    assert not errors
    assert review["secrets"] == ["EXAMPLE_KEY"]
    assert "api.example.com" in review["network_hosts"]
    assert any("literal credentials" in w for w in warnings)
    broken = {"name": "Broken", "graph": {"nodes": "nope"}}
    errs, _, _ = content._check_item("automation", M.validate_item("automation", broken)[0], pkg, "b")
    assert errs and "can't be read" in errs[0]


def test_video_template_must_use_placeholders():
    tl = {"clips": [{"placeholder": "shot_1", "duration_s": 3}], "overlays": [{"text": "Hi {{name}}"}]}
    item = {"name": "Promo", "timeline": tl}
    pkg = _pkg({("video_template", "promo"): item})
    errors, _, review = content._check_item(
        "video_template", M.validate_item("video_template", item)[0], pkg, "p"
    )
    assert (
        not errors
        and review["placeholders"] == {"shot_1": "video or image"}
        and review["variables"] == ["name"]
    )
    with_file = {"name": "P", "timeline": {"clips": [{"asset_id": str(uuid.uuid4())}]}}
    errors, _, _ = content._check_item(
        "video_template", M.validate_item("video_template", with_file)[0], pkg, "p"
    )
    assert errors and "placeholders" in errors[0]


def test_placeholders_for_files_on_export():
    a = str(uuid.uuid4())
    t, n = content._placeholders_for_files(
        {"clips": [{"asset_id": a, "label": "Hero"}, {"placeholder": "x"}], "captions": {"asset_id": a}}
    )
    assert n == 2 and a not in json.dumps(t)
    assert t["clips"][0]["placeholder"] == "file_1" and t["captions"]["placeholder"] == "file_2"


def test_knowledge_and_brand_kit_files_must_be_in_their_folder():
    k = {"name": "Handbook", "documents": [{"title": "Other", "file": "files/knowledge/other/a.md"}]}
    pkg = _pkg({("knowledge", "handbook"): k}, {"files/knowledge/other/a.md": b"# hi"})
    errors, _, _ = content._check_item("knowledge", M.validate_item("knowledge", k)[0], pkg, "handbook")
    assert errors and "not in the package" in errors[0]
    bk = {"name": "Brand", "fonts": [{"file": "files/brand_kits/brand/f.ttf", "family": "F"}]}
    pkg = _pkg({("brand_kit", "brand"): bk}, {"files/brand_kits/brand/f.ttf": b"not a font"})
    errors, _, _ = content._check_item("brand_kit", M.validate_item("brand_kit", bk)[0], pkg, "brand")
    assert errors and errors[0].startswith("Font F")


def test_permissions_of():
    perms = content.permissions_of(
        {
            ("agent", "a"): {"tools": ["calculate", "http_request"]},
            ("automation", "b"): {"graph": content.sanitise_graph(GRAPH)[0]},
        }
    )
    assert perms["sensitive_tools"] == ["http_request"]
    assert "CALL_AUTHORIZATION" in perms["secrets"]
    assert "hooks.example.net" in perms["network_hosts"]


class FakeSession:
    def __init__(self, rows):
        self.rows = rows

    async def get(self, _model, key):
        return self.rows.get(key)


async def test_signature_state_trust_and_signer_change():
    priv, _ = new_keypair()
    signed = _pkg({("prompt_library", "p"): _prompts()}, signer=lambda mb: sign_manifest(priv, mb, "Pub"))
    unsigned = _pkg({("prompt_library", "p"): _prompts()})
    ex = content.Existing()
    st = await content.signature_state(FakeSession({}), signed, ex)
    assert st["status"] == "valid" and st["trust"] == "new" and not st["verified"]
    fp = st["fingerprint"]
    trusted = SimpleNamespace(trust="trusted", name="Known publisher")
    st = await content.signature_state(FakeSession({fp: trusted}), signed, ex)
    assert st["verified"] and st["publisher_name"] == "Known publisher"
    st = await content.signature_state(FakeSession({}), unsigned, ex)
    assert st["status"] == "unsigned" and not st["verified"]
    ex.installed = SimpleNamespace(signer_fingerprint="f" * 64, items=[])
    st = await content.signature_state(FakeSession({fp: trusted}), signed, ex)
    assert st["signer_changed"]
    st = await content.signature_state(FakeSession({}), unsigned, ex)  # signed before, unsigned now
    assert st["signer_changed"]
    ex.installed = SimpleNamespace(signer_fingerprint=fp, items=[])
    st = await content.signature_state(FakeSession({fp: trusted}), signed, ex)
    assert not st["signer_changed"]
    tampered = dataclasses.replace(
        signed, manifest_bytes=signed.manifest_bytes.replace(b"Prompts", b"Promptz")
    )
    st = await content.signature_state(FakeSession({fp: trusted}), tampered, ex)
    assert st["status"] == "invalid" and not st["signer_changed"] and not st["verified"]


def _prompts() -> dict:
    return {"name": "Prompts", "slug": "p", "prompts": [{"title": "t", "text": "x"}]}


@pytest.mark.parametrize(
    ("policy", "sig", "trust", "expect"),
    [
        (HubPolicy(), "unsigned", None, []),
        (HubPolicy(), "invalid", None, ["invalid"]),
        (HubPolicy(), "valid", "blocked", ["blocked"]),
        (HubPolicy(require_signature=True), "unsigned", None, ["signed packages"]),
        (HubPolicy(trusted_only=True), "valid", "tofu", ["trusts"]),
        (HubPolicy(trusted_only=True), "valid", "own", []),
        (HubPolicy(allow_imports=False), "valid", "own", ["turned off"]),
        (HubPolicy(deny_packages=["test-*"]), "valid", "own", ["blocked the package"]),
    ],
)
def test_policy_problems(policy, sig, trust, expect):
    problems = policy_problems(policy, name="test-pack", signature_status=sig, trust=trust)
    assert len(problems) == len(expect)
    for needle, p in zip(expect, problems, strict=True):
        assert needle in p


def test_policy_validation():
    with pytest.raises(ValueError):
        HubPolicy(deny_packages=["Bad Name"])
    assert HubPolicy(deny_packages=[" foo-* ", "foo-*", ""]).deny_packages == ["foo-*"]
