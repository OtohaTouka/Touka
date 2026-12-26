"""設了 OpenAI 中轉站，金鑰只送中轉站；中轉站的模型清單查不到不等於金鑰無效（ADR-0248 修訂）.

設定頁讓人把 ``OPENAI_BASE_URL`` 改成中轉站之後，模型清單、存檔時的金鑰測試、健康檢查與少數走
Responses 的模型不能還寫死官方網址。看的是實際送出的請求（替身接住，不連網）；金鑰是編的。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from src import config
from src.adapters.schemas import OpenAIChatRequest
from src.handlers.adapters.openai_adapter import OpenAIAdapter
from src.models.identity import AgentIdentity
from src.routers import models as models_router
from src.services import completion
from src.services.completion import complete_once
from src.services.dispatchers.route_family import ModelRoute, resolve_model_route
from src.services.dispatchers.utils import get_provider_info
from src.services.identity_router import get_verified_identity
from src.services.model_manager import model_manager
from src.services.models.fetcher import fetch_openai_models
from src.services.models.manager import ModelManager
from src.services.models.routes import CustomRouteDisposition, CustomRouteResolution
from src.services.providers import registry

from tests.helpers.stream_transport import FakeUpstream, Reply, json_reply, stream_reply

ADMIN = AgentIdentity.for_role(agent_id="AdminUser", role="admin", is_human=True)
CALLER = AgentIdentity(agent_id="DebugAgent")
KEY = "synthetic-relay-key"
OFFICIAL = "https://api.openai.com/v1"
RELAY = "https://relay.example/v1"
# 設定頁填得進去的三種寫法：基底、只有主機、寫成變數（重開後展不開）
RELAYS = {"base": RELAY, "host-only": "https://relay.example", "variable": "${GW}"}
RESPONSES_MODEL = "gpt-6-astra"
CHAT_REPLY = {
    "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1},
}
# Responses 才有的欄位：送到 Chat 端點會被拒絕
RESPONSES_ONLY = {"input", "instructions", "max_output_tokens", "store", "include", "reasoning"}


@pytest.fixture(autouse=True)
def _openai(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "OPENAI_API_KEY", KEY)
    monkeypatch.setattr(config, "OPENAI_BASE_URL", OFFICIAL)
    monkeypatch.setattr(model_manager, "_discovery_errors", {})
    monkeypatch.setattr(ModelManager, "get_models", lambda _self: [])
    monkeypatch.setattr(ModelManager, "resolve_custom_route", lambda _self, _m:
                        CustomRouteResolution(disposition=CustomRouteDisposition.UNKNOWN))
    monkeypatch.setattr(completion, "accumulate_token_usage", lambda *_a, **_k: None)
    monkeypatch.setattr(completion, "log_usage_audit", lambda *_a, **_k: None)
    monkeypatch.setattr(completion.autonomy_service, "is_over_budget", lambda _i: False)


def _route() -> ModelRoute:
    return resolve_model_route(
        RESPONSES_MODEL, manager=model_manager, provider_info=get_provider_info
    )


async def _list() -> None:
    await fetch_openai_models(KEY, lambda _name: False)


async def _probe() -> dict[str, str]:
    return await model_manager.probe_provider_keys({"OPENAI_API_KEY"})


async def _health() -> None:
    app = FastAPI()
    app.include_router(models_router.router)
    app.dependency_overrides[get_verified_identity] = lambda: ADMIN
    reply = TestClient(app).post(f"/models/{RESPONSES_MODEL}/health")
    assert reply.json()["status"] == "healthy"


async def _one_shot() -> None:
    result = await complete_once(CALLER, "reviewer", RESPONSES_MODEL, "s", "u", 256, 3.0)
    assert (result.ok, result.text) == (True, "ok")


async def _chat_turn() -> None:
    """主迴圈的一輪，帶一個工具."""
    route = _route()
    tool = {"type": "function", "function": {"name": "look", "parameters": {"type": "object"}}}
    request = OpenAIChatRequest(
        model=RESPONSES_MODEL, messages=[{"role": "user", "content": "hi"}], tools=[tool]
    )
    adapter = OpenAIAdapter(stream=True)
    state = await adapter.prepare_request(request, {
        "url": route.url, "provider": route.provider, "api_key": route.api_key,
        "custom_connection": False,
    })
    async for _ in adapter.send_round(state):
        pass
    await adapter.close(state)


# 做什麼 → （怎麼做、替身的回應、網址的結尾）
PLACES: dict[str, tuple[Any, Any, str]] = {
    "model-list": (_list, lambda: json_reply({"data": []}), "/v1/models"),
    "key-probe": (_probe, lambda: json_reply({"data": []}), "/v1/models"),
    "health-check": (_health, lambda: json_reply(CHAT_REPLY), "/v1/chat/completions"),
    "one-shot": (_one_shot, lambda: json_reply(CHAT_REPLY), "/v1/chat/completions"),
    "chat-turn": (_chat_turn, lambda: stream_reply(CHAT_REPLY, "one"), "/v1/chat/completions"),
}


@pytest.fixture
def owned_by_openai(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models_router, "get_model_metadata", lambda _m: {"owned_by": "openai"})


@pytest.mark.usefixtures("owned_by_openai")
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("relay", RELAYS.values(), ids=RELAYS)
async def test_the_relay_key_only_goes_to_the_relay(monkeypatch, relay, place):
    act, reply, path = PLACES[place]
    monkeypatch.setattr(config, "OPENAI_BASE_URL", relay)
    upstream = FakeUpstream([reply()]).install(monkeypatch)

    await act()

    (request,) = upstream.requests
    sent, wanted = request.url, httpx.URL(relay.removesuffix("/v1") + path)
    # 沒展開的變數沒有主機，httpx 會在前面補一條斜線
    assert (sent.scheme, sent.host, sent.path.lstrip("/")) == (
        wanted.scheme, wanted.host, wanted.path.lstrip("/")
    )
    assert request.headers["authorization"] == f"Bearer {KEY}"


@pytest.mark.usefixtures("owned_by_openai")
@pytest.mark.parametrize("place", ["model-list", "key-probe", "health-check"])
@pytest.mark.parametrize("official", [OFFICIAL, f"{OFFICIAL}/", "https://api.openai.com"])
async def test_the_official_address_is_still_used_by_default(monkeypatch, official, place):
    act, reply, path = PLACES[place]
    monkeypatch.setattr(config, "OPENAI_BASE_URL", official)
    upstream = FakeUpstream([reply()]).install(monkeypatch)

    await act()

    assert [str(request.url) for request in upstream.requests] == [
        f"https://api.openai.com{path}"
    ]


# ── 走 Responses 的模型 ─────────────────────────────────────────────────


async def test_a_responses_model_uses_chat_through_a_relay(monkeypatch):
    """中轉站多半只有 Chat：格式也要跟著換，不能把 Responses 的欄位送過去."""
    monkeypatch.setattr(config, "OPENAI_BASE_URL", RELAY)
    upstream = FakeUpstream([stream_reply(CHAT_REPLY, "one")]).install(monkeypatch)

    assert _route() == ModelRoute(
        "openai", api_key=KEY, url=f"{RELAY}/chat/completions", provider="OpenAI"
    )
    await _chat_turn()

    (sent,) = upstream.sent
    assert [message["content"] for message in sent["messages"]] == ["hi"]
    assert [tool["function"]["name"] for tool in sent["tools"]] == ["look"]
    assert not RESPONSES_ONLY & set(sent)


@pytest.mark.parametrize(
    "official", [OFFICIAL, f"{OFFICIAL}/", "https://api.openai.com", f"{OFFICIAL}/chat/completions"]
)
def test_a_responses_model_still_uses_responses_at_the_official_site(monkeypatch, official):
    monkeypatch.setattr(config, "OPENAI_BASE_URL", official)

    assert _route() == ModelRoute("responses", api_key=KEY, url=OFFICIAL, provider="OpenAI")


# ── 存檔時的金鑰測試 ─────────────────────────────────────────────────────


NO_ANSWER = {
    "404": lambda: json_reply({}, 404),
    "429": lambda: json_reply({}, 429),
    "500": lambda: json_reply({}, 500),
    "not-json": lambda: json_reply("<html>welcome</html>"),
    "timeout": lambda: Reply(error=httpx.ConnectTimeout("synthetic")),
}


@pytest.mark.parametrize("reply", NO_ANSWER.values(), ids=NO_ANSWER)
async def test_a_relay_without_a_model_list_is_not_a_bad_key(monkeypatch, reply):
    """很多中轉站沒有模型清單：說成金鑰無效會讓人一直重填."""
    monkeypatch.setattr(config, "OPENAI_BASE_URL", RELAY)
    FakeUpstream([reply()]).install(monkeypatch)

    assert await _probe() == {"OPENAI_API_KEY": "unverified"}


@pytest.mark.parametrize("status", [401, 403])
async def test_a_relay_that_refuses_the_key_says_so(monkeypatch, status):
    monkeypatch.setattr(config, "OPENAI_BASE_URL", RELAY)
    FakeUpstream([json_reply({}, status)]).install(monkeypatch)

    assert await _probe() == {"OPENAI_API_KEY": "invalid:auth"}


async def test_a_relay_that_lists_models_confirms_the_key(monkeypatch):
    monkeypatch.setattr(config, "OPENAI_BASE_URL", RELAY)
    FakeUpstream([json_reply({"data": []})]).install(monkeypatch)

    assert await _probe() == {"OPENAI_API_KEY": "valid"}


@pytest.mark.parametrize(("status", "code"), [(404, "not_found"), (401, "auth"), (500, "http_500")])
async def test_the_official_site_keeps_its_exact_answer(monkeypatch, status, code):
    FakeUpstream([json_reply({}, status)]).install(monkeypatch)

    assert await _probe() == {"OPENAI_API_KEY": f"invalid:{code}"}


async def test_another_provider_keeps_its_exact_answer(monkeypatch):
    """OpenAI 設了中轉站，不影響別家的判斷."""
    monkeypatch.setattr(config, "OPENAI_BASE_URL", RELAY)
    monkeypatch.setattr(config, "GROK_API_KEY", KEY)
    FakeUpstream([json_reply({}, 404)]).install(monkeypatch)

    assert await model_manager.probe_provider_keys({"GROK_API_KEY"}) == {
        "GROK_API_KEY": "invalid:not_found"
    }


# ── 兩個判斷的對照表 ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("url", "official", "models"),
    [
        (OFFICIAL, True, f"{OFFICIAL}/models"),
        (f"{OFFICIAL}/", True, f"{OFFICIAL}/models"),
        ("https://api.openai.com", True, f"{OFFICIAL}/models"),
        (f"{OFFICIAL}/chat/completions", True, f"{OFFICIAL}/models"),
        ("https://API.OpenAI.com:443/v1", True, "https://API.OpenAI.com:443/v1/models"),
        ("http://api.openai.com/v1", False, "http://api.openai.com/v1/models"),
        ("https://api.openai.com:8443/v1", False, "https://api.openai.com:8443/v1/models"),
        ("https://api.openai.com/openai/v1", False, "https://api.openai.com/openai/v1/models"),
        ("https://api.openai.com.relay.example/v1", False,
         "https://api.openai.com.relay.example/v1/models"),
        ("https://api.openai.com@relay.example/v1", False,
         "https://api.openai.com@relay.example/v1/models"),
        ("https://api.openai.com:x/v1", False, "https://api.openai.com:x/v1/models"),
        (RELAY, False, f"{RELAY}/models"),
        ("https://relay.example", False, f"{RELAY}/models"),
        (f"{RELAY}/chat/completions?v=1", False, f"{RELAY}/models?v=1"),
        ("${GW}", False, "${GW}/v1/models"),
    ],
)
def test_official_or_not_and_where_the_list_is(monkeypatch, url, official, models):
    monkeypatch.setattr(config, "OPENAI_BASE_URL", url)

    assert registry.is_official_openai(url) is official
    assert registry.is_relayed("openai") is not official
    assert registry.models_list_url(registry.spec_by_id("openai")) == models


def test_no_address_is_not_the_official_one():
    assert registry.is_official_openai("") is False
