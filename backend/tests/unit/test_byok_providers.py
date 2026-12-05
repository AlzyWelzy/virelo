# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bring-your-own-key external providers without any external service.

Every provider's HTTP API is an httpx2.MockTransport; keys are made-up strings. No request leaves the process.
The provider and model classes are Pydantic AI's own (OpenAI, Anthropic, Google, Mistral, OpenRouter), so these
tests check the real wiring: which endpoint is called, which header carries the key, and that every failure
becomes a clear sentence that never quotes the key.
"""

from __future__ import annotations

import json
import uuid

import httpx2
import pytest
from pydantic_ai import Agent
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from virelo.byok import catalog, errors, http, policy, service
from virelo.byok.catalog import ModelRef, make_ref, parse_ref, split_usage
from virelo.byok.models import ExternalModel, ExternalModelFailed, build_model, planning_model
from virelo.db.models_byok import ExternalAIModel, ExternalAIProvider

KEY = "sk-unit-test-not-a-real-key-7f3a9Qz"

# ---------------------------------------------------------------------------- model refs and labels


def test_model_ref_round_trip_keeps_colons_in_model_names():
    pid = uuid.uuid4()
    ref = make_ref("openai_compatible", pid, "llama3:8b-instruct")
    assert ref == f"byok:openai_compatible:{pid}:llama3:8b-instruct"
    assert parse_ref(ref) == ModelRef("openai_compatible", pid, "llama3:8b-instruct")
    assert catalog.is_ref(ref) and not catalog.is_ref("virelo-chat") and not catalog.is_ref("")


@pytest.mark.parametrize(
    "bad",
    [
        "byok:",
        "byok:openai",
        f"byok:unknown:{uuid.uuid4()}:m",
        f"byok:openai:{uuid.uuid4()}:",
        "byok:openai:x:m",
    ],
)
def test_malformed_refs_are_refused(bad):
    with pytest.raises(ValueError):
        parse_ref(bad)


def test_key_hint_and_purpose():
    assert catalog.key_hint(KEY) == f"…{KEY[-4:]}"
    assert catalog.key_hint("short") == "" and catalog.key_hint("") == ""
    ws, p1, p2 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    assert catalog.key_purpose(ws, p1) != catalog.key_purpose(ws, p2)
    assert catalog.key_purpose(ws, p1) != catalog.key_purpose(uuid.uuid4(), p1)


def test_usage_split_by_model():
    assert split_usage(100, {"ext:openai:gpt": 70}, "virelo-chat") == [
        ("ext:openai:gpt", 70),
        ("virelo-chat", 30),
    ]
    assert split_usage(50, {"ext:openai:gpt": 50}, "virelo-chat") == [("ext:openai:gpt", 50)]
    assert split_usage(0, None, "virelo-chat") == [("virelo-chat", 0)]
    assert split_usage(10, {"x": 0}, "local") == [("local", 10)]


def test_model_names():
    assert catalog.check_model_name("openai", " gpt-x ") == "gpt-x"
    assert catalog.check_model_name("openrouter", "vendor/model") == "vendor/model"
    for kind, bad in [("openai", ""), ("openai", "a b"), ("openai", "byok:x"), ("openrouter", "model")]:
        with pytest.raises(ValueError):
            catalog.check_model_name(kind, bad)


def test_kinds_have_no_preselected_provider():
    # The local model is the default everywhere: nothing in the catalog is "on" or chosen by default.
    p = policy.from_value(None)
    assert not p.enabled and not any(p.allows(k) for k in catalog.ALL_KINDS)
    assert set(catalog.ALL_KINDS) == {
        "openai_compatible",
        "openai",
        "anthropic",
        "google",
        "mistral",
        "openrouter",
    }
    assert catalog.KINDS["openai_compatible"].endpoint == ""  # only what the workspace enters


# ---------------------------------------------------------------------------- the installation switch


def test_policy_defaults_off_and_filters_unknown_values():
    assert policy.from_value({}).enabled is False
    assert policy.from_value({"enabled": "yes"}).enabled is False  # only a real true switches it on
    p = policy.from_value(
        {"enabled": True, "allowed_kinds": ["anthropic", "bogus"], "private_hosts": ["LLM:8000", 3, ""]}
    )
    assert p.enabled and p.allowed_kinds == ("anthropic",)
    assert p.allows("anthropic") and not p.allows("openai")
    assert p.private_hosts == frozenset({"llm:8000"})
    assert policy.from_value(p.as_dict()) == p


def _provider(**kw) -> ExternalAIProvider:
    base = dict(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        kind="openai",
        name="Team OpenAI",
        base_url="",
        key_enc=b"x",
        enabled=True,
    )
    return ExternalAIProvider(**{**base, **kw})


def test_unavailable_reasons():
    on = policy.ExternalAIPolicy(enabled=True)
    off = policy.ExternalAIPolicy()
    p = _provider()
    m = ExternalAIModel(model="gpt-x", label="", enabled=True)
    assert service.unavailable_reason(on, p, m) == ""
    assert "switched off" in service.unavailable_reason(off, p, m)
    only_anthropic = policy.ExternalAIPolicy(enabled=True, allowed_kinds=("anthropic",))
    assert "does not allow OpenAI" in service.unavailable_reason(only_anthropic, p, m)
    assert "disabled in this workspace" in service.unavailable_reason(on, _provider(enabled=False), m)
    assert "no API key" in service.unavailable_reason(on, _provider(key_enc=None), m)
    # an OpenAI-compatible server may need no key
    assert service.unavailable_reason(on, _provider(kind="openai_compatible", key_enc=None), m) == ""
    m.enabled = False
    assert "model gpt-x is disabled" in service.unavailable_reason(on, p, m)


# ---------------------------------------------------------------------------- errors


def test_scrub_never_leaks_keys():
    text = f"Incorrect API key provided: {KEY}. Also sk-abc***9Qz and AIzaSyD-not-a-real-google-key-123."
    out = errors.scrub(text, KEY)
    assert KEY not in out and "9Qz" not in out and "AIzaSy" not in out
    assert "[key]" in out


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, "rejected the API key (HTTP 401)"),
        (403, "rejected the API key (HTTP 403)"),
        (429, "rate-limiting"),
        (404, "does not know this model"),
        (500, "unavailable right now"),
        (418, "HTTP 418"),
    ],
)
def test_friendly_http_errors(status, expected):
    e = ModelHTTPError(status, "m", {"error": {"message": f"details {KEY}"}})
    msg = errors.friendly(e, "Acme AI", KEY)
    assert expected in msg, msg
    assert KEY not in msg


def test_describe_failure_finds_the_external_error_in_a_cause_chain():
    from temporalio.exceptions import ActivityError, ApplicationError, RetryState

    inner = ApplicationError(
        "Acme AI rejected the API key (HTTP 401).", type=errors.ERROR_TYPE, non_retryable=True
    )
    outer = ActivityError(
        "Activity task failed",
        scheduled_event_id=1,
        started_event_id=2,
        identity="w",
        activity_type="model_request",
        activity_id="1",
        retry_state=RetryState.NON_RETRYABLE_FAILURE,
    )
    outer.__cause__ = inner
    assert errors.describe_failure(outer) == "Acme AI rejected the API key (HTTP 401)."
    # anything else reads as before
    assert errors.describe_failure(ValueError("boom")) == "ValueError: boom"


# ---------------------------------------------------------------------------- base URLs and the SSRF guard


async def test_base_url_checks(monkeypatch):
    async def resolve(host: str) -> list[str]:
        if host in ("models.example.org",):
            return ["203.0.113.10"]
        raise ValueError("private")

    monkeypatch.setattr(http, "_resolve_public", resolve)
    assert (
        await http.check_base_url("https://models.example.org/v1/", frozenset())
        == "https://models.example.org/v1"
    )
    assert await http.check_base_url("models.example.org/v1", frozenset()) == "https://models.example.org/v1"
    with pytest.raises(ValueError, match="private or internal"):
        await http.check_base_url("https://llm.internal/v1", frozenset())
    with pytest.raises(ValueError, match="must use https"):
        await http.check_base_url("http://models.example.org/v1", frozenset())
    with pytest.raises(ValueError, match="query"):
        await http.check_base_url("https://models.example.org/v1?x=1", frozenset())
    with pytest.raises(ValueError, match="user name"):
        await http.check_base_url("https://u:p@models.example.org/v1", frozenset())
    # an administrator's explicit allowance of one local server (exact host:port)
    assert await http.check_base_url("http://llm:8000/v1", frozenset({"llm:8000"})) == "http://llm:8000/v1"
    with pytest.raises(ValueError):
        await http.check_base_url("http://llm:9000/v1", frozenset({"llm:8000"}))


async def test_guarded_client_refuses_private_addresses():
    async with http.make_client(frozenset()) as c:
        with pytest.raises(httpx2.ConnectError, match="private or internal"):
            await c.get("http://127.0.0.1:9/v1/models")
        with pytest.raises(httpx2.ConnectError, match="private or internal"):
            await c.get("http://169.254.169.254/latest/meta-data/")


async def test_guarded_client_allows_only_the_listed_private_host():
    async with http.make_client(frozenset({"127.0.0.1:9"})) as c:
        # allowed: it really tries to connect (nothing listens on port 9, so the error is a plain refusal)
        with pytest.raises(httpx2.ConnectError) as ei:
            await c.get("http://127.0.0.1:9/v1/models")
        assert "private or internal" not in str(ei.value)
        with pytest.raises(httpx2.ConnectError, match="private or internal"):
            await c.get("http://127.0.0.1:10/v1/models")


def test_fixed_providers_never_get_the_private_allowance(monkeypatch):
    seen: list[frozenset[str]] = []
    real = http.make_client

    def spy(hosts=frozenset(), **kw):
        seen.append(hosts)
        return real(hosts, **kw)

    monkeypatch.setattr("virelo.byok.models.make_client", spy)
    build_model("openai", "gpt-x", key=KEY, private_hosts=frozenset({"llm:8000"}))
    build_model(
        "openai_compatible", "m", key="", base_url="http://llm:8000/v1", private_hosts=frozenset({"llm:8000"})
    )
    assert seen == [frozenset(), frozenset({"llm:8000"})]


# ---------------------------------------------------------------------------- each provider's wiring


class Recorder:
    def __init__(self, status: int = 401, body: dict | None = None) -> None:
        self.status, self.body = status, body or {"error": {"message": f"bad key {KEY}"}}
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return httpx2.Response(self.status, json=self.body)


@pytest.mark.parametrize(
    ("kind", "host", "header", "value"),
    [
        ("openai", "api.openai.com", "authorization", f"Bearer {KEY}"),
        ("openai_compatible", "models.example.org", "authorization", f"Bearer {KEY}"),
        ("anthropic", "api.anthropic.com", "authorization", f"Bearer {KEY}"),
        ("google", "generativelanguage.googleapis.com", "x-goog-api-key", KEY),
        ("mistral", "api.mistral.ai", "authorization", f"Bearer {KEY}"),
        ("openrouter", "openrouter.ai", "authorization", f"Bearer {KEY}"),
    ],
)
async def test_each_provider_sends_the_key_to_its_own_endpoint(kind, host, header, value):
    rec = Recorder(401)
    model = build_model(
        kind,
        "vendor/some-model" if kind == "openrouter" else "some-model",
        key=KEY,
        base_url="https://models.example.org/v1" if kind == "openai_compatible" else "",
        provider_label="Acme",
        transport=httpx2.MockTransport(rec),
    )
    assert isinstance(model, ExternalModel)
    with pytest.raises(ExternalModelFailed) as ei:
        await Agent(model).run("hi")
    msg = str(ei.value)
    assert "Acme rejected the API key (HTTP 401)" in msg, msg
    assert KEY not in msg
    assert rec.requests, "no request was sent"
    req = rec.requests[0]
    assert req.url.host == host
    assert req.headers.get(header) == value


async def test_openai_compatible_answer_and_usage():
    def answer(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        assert body["model"] == "local-llama" and body["messages"][-1]["content"] == "Say OK."
        return httpx2.Response(
            200,
            json={
                "id": "c1",
                "object": "chat.completion",
                "created": 0,
                "model": "local-llama",
                "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10},
            },
        )

    model = build_model(
        "openai_compatible", "local-llama", key="", base_url="https://models.example.org/v1",
        transport=httpx2.MockTransport(answer),
    )  # fmt: skip
    assert await service.probe(model) == {"input_tokens": 9, "output_tokens": 1}


async def test_rate_limit_and_timeouts_are_clear():
    model = build_model(
        "openai",
        "gpt-x",
        key=KEY,
        transport=httpx2.MockTransport(
            lambda r: httpx2.Response(429, json={"error": {"message": "slow down"}})
        ),
    )
    with pytest.raises(ExternalModelFailed, match="rate-limiting"):
        await Agent(model).run("hi", model_settings={"max_tokens": 5})

    def slow(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout("timed out", request=request)

    model = build_model("openai", "gpt-x", key=KEY, transport=httpx2.MockTransport(slow))
    with pytest.raises(ExternalModelFailed) as ei:
        await Agent(model).run("hi")
    assert "did not answer in time" in str(ei.value) or "Could not connect" in str(ei.value), str(ei.value)


def test_planning_model_matches_the_real_class_and_never_sends():
    for kind in catalog.ALL_KINDS:
        name = "vendor/m-1" if kind == "openrouter" else "m-1"
        plan = planning_model(kind, name)
        real = build_model(kind, name, key=KEY, base_url="https://models.example.org/v1").wrapped
        assert type(plan) is type(real) and plan.system == real.system and plan.model_name == name


async def test_planning_model_refuses_to_send():
    with pytest.raises(Exception, match="activities only"):
        await Agent(planning_model("openai", "gpt-x")).run("hi")


# ---------------------------------------------------------------------------- model lists


@pytest.mark.parametrize(
    ("kind", "payload", "expected", "path"),
    [
        ("openai", {"data": [{"id": "gpt-b"}, {"id": "gpt-a"}]}, ["gpt-a", "gpt-b"], "/v1/models"),
        ("openai_compatible", {"data": [{"id": "llama"}]}, ["llama"], "/v1/models"),
        ("openrouter", {"data": [{"id": "x/y"}]}, ["x/y"], "/api/v1/models"),
        ("mistral", {"data": [{"id": "mistral-small"}]}, ["mistral-small"], "/v1/models"),
        ("anthropic", {"data": [{"id": "claude-x"}]}, ["claude-x"], "/v1/models"),
        (
            "google",
            {
                "models": [
                    {"name": "models/gemini-x", "supportedGenerationMethods": ["generateContent"]},
                    {"name": "models/embed-x", "supportedGenerationMethods": ["embedContent"]},
                ]
            },
            ["gemini-x"],
            "/v1beta/models",
        ),
    ],
)
async def test_list_models(kind, payload, expected, path):
    rec = Recorder(200, payload)
    names = await service.list_models(
        kind, KEY, "https://models.example.org/v1", transport=httpx2.MockTransport(rec)
    )
    assert names == expected
    assert rec.requests[0].url.path == path


async def test_list_models_reports_a_bad_key_without_quoting_it():
    with pytest.raises(errors.ExternalModelUnavailable) as ei:
        await service.list_models("openai", KEY, transport=httpx2.MockTransport(Recorder(401)))
    assert "rejected the API key" in str(ei.value) and KEY not in str(ei.value)


# ---------------------------------------------------------------------------- resolution (TestModel/FunctionModel)


async def test_resolver_ignores_other_model_names():
    from virelo.byok.resolver import resolve

    class Ctx:
        deps = None

    assert await resolve(Ctx(), "virelo-chat") is None  # type: ignore[arg-type]
    assert await resolve(Ctx(), "openai:gpt-x") is None  # type: ignore[arg-type]


async def test_eval_target_runs_on_the_chosen_workspace_model(monkeypatch):
    """An evaluation target with a workspace model: the agent runs on it (here a FunctionModel standing in for
    the provider), and its tokens are reported under the external model's label."""
    from virelo.evals import targets

    pid = uuid.uuid4()
    ref = make_ref("openai", pid, "gpt-eval")
    choice = service.Choice(ref=ref, usage_label="ext:openai:gpt-eval", model="gpt-eval", kind="openai")
    seen: list[tuple[str, str, str]] = []

    async def external_choice(target, user_id, workspace_id):
        return choice

    def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("answer from the workspace model")])

    async def open_model(user_id, workspace_id, model_ref):
        seen.append((user_id, workspace_id, model_ref))
        return ExternalModel(FunctionModel(reply), provider_label="Acme", secret=KEY)

    async def roster(user_id, workspace_id):
        return []

    monkeypatch.setattr(targets, "external_choice", external_choice)
    monkeypatch.setattr(targets, "load_roster", roster)
    monkeypatch.setattr(service, "open_model", open_model)
    user, ws = uuid.uuid4(), uuid.uuid4()
    target = targets.Target(type="chat", model_id=uuid.uuid4())
    out = await targets.run_target(target, user, ws, "What is 2+2?")
    assert out.error == "", out.error
    assert out.output == "answer from the workspace model"
    assert seen == [(str(user), str(ws), ref)]
    assert set(out.usage["by_model"]) == {"ext:openai:gpt-eval"}
    assert (
        out.usage["by_model"]["ext:openai:gpt-eval"] == out.usage["input_tokens"] + out.usage["output_tokens"]
    )


async def test_eval_target_with_an_unavailable_model_is_a_case_error(monkeypatch):
    from virelo.evals import targets

    async def external_choice(target, user_id, workspace_id):
        raise errors.ExternalModelUnavailable("External AI providers are switched off on this installation.")

    monkeypatch.setattr(targets, "external_choice", external_choice)
    out = await targets.run_target(
        targets.Target(type="chat", model_id=uuid.uuid4()), uuid.uuid4(), uuid.uuid4(), "x"
    )
    assert out.error == "External AI providers are switched off on this installation."


def test_knowledge_targets_ignore_a_model():
    from virelo.evals.targets import Target

    assert Target(type="knowledge", model_id=uuid.uuid4()).model_id is None


def test_agent_config_accepts_a_model_id():
    from virelo.agents.config import AgentConfig, to_spec

    mid = uuid.uuid4()
    cfg = AgentConfig(model_id=mid)
    dumped = cfg.model_dump(mode="json")
    assert dumped["model_id"] == str(mid)
    spec = to_spec(agent_id=uuid.uuid4(), key="a", name="A", version=1, config=dumped)
    assert spec.model == "" and spec.model_error == ""  # resolved by the activity that loads the spec


async def test_sub_agent_with_an_unavailable_external_model_refuses_instead_of_falling_back():
    from virelo.agents import custom
    from virelo.agents.deps import ChatDeps
    from virelo.agents.spec import AgentSpec

    parent = ChatDeps(user_id=str(uuid.uuid4()), workspace_id=str(uuid.uuid4()), run_id="r")
    spec = AgentSpec(id="a", key="writer-x", name="Writer X", version=1, model_error="switched off")
    out = await custom.run_custom(parent, spec, "Draft it.", "delegation")
    assert out == "The agent Writer X could not run: switched off"
    assert parent.sub_requests == 0
