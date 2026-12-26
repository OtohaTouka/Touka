"""ADR-0111 — 原生模型 per-model 取樣參數編輯（TDD）。

Covers:
  - ModelSettingsUpdate 取樣參數驗證（範圍）
  - patch_model_settings 持久化 temperature/top_p/top_k
  - NativeModelLayer：fill-when-absent、不覆蓋客戶端明確值、跳過 custom/proxy、未知模型 no-op
  - Claude 轉譯器自來源請求轉發取樣參數（修硬寫 temperature=1.0）
  - Gemini 轉譯器不再組 generationConfig（model-p0：取樣參數一律不送）
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from src.adapters.openai_to_claude import convert_openai_to_anthropic
from src.adapters.openai_to_gemini import convert_openai_to_gemini
from src.adapters.schemas import AnthropicRequest, OpenAIChatRequest
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.middleware.layers.native_model_layer import NativeModelLayer
from src.models.identity import AgentIdentity
from src.routers import models as models_router
from src.routers.models import ModelSettingsUpdate
from src.services import agent_service as agent_module
from src.services.dispatchers.utils import convert_to_openai
from src.services.identity_router import get_verified_identity
from src.services.models import ModelManager, model_manager
from src.services.models import manager as models_manager
from src.services.providers import registry

ADMIN = AgentIdentity.for_role(agent_id="admin", role="admin", is_human=True)


def _patch_native_get_models(monkeypatch, models):
    """為 NativeModelLayer 覆寫 model_manager.get_models（**patch 類別方法**）。

    嚴禁改用 ``monkeypatch.setattr(<實例>, "get_models", …)``：``get_models`` 是繼承自
    ``ModelManager`` 的類別方法，monkeypatch 還原時以 ``setattr(舊值)`` 而非 ``delattr``，
    會在**共用單例** ``model_manager`` 上殘留一個實例屬性、永久遮蔽類別方法 → 污染後續
    測試（曾致 ``test_group_chat.py::test_toukagroup_visibility_in_models`` 在某些
    pytest-randomly 次序下 ``/v1/models`` 回空、ToukaGroup 消失）。patch 類別方法時該屬性
    本就存在於類別，monkeypatch 能正確還原、不留殘影。
    """
    monkeypatch.setattr(
        ModelManager, "get_models", lambda self, _include_offline=True: list(models)
    )


def _req(**kw) -> OpenAIChatRequest:
    base = {"model": "gpt-4o", "messages": [{"role": "user", "content": "hi"}]}
    base.update(kw)
    return OpenAIChatRequest(**base)


# ── ModelSettingsUpdate 驗證 ──────────────────────────────────────────────────

def test_settings_update_rejects_out_of_range():
    with pytest.raises(ValidationError):
        ModelSettingsUpdate(temperature=3.0)
    with pytest.raises(ValidationError):
        ModelSettingsUpdate(top_p=1.5)
    with pytest.raises(ValidationError):
        ModelSettingsUpdate(top_k=0)


def test_settings_update_accepts_valid():
    s = ModelSettingsUpdate(temperature=0.3, top_p=0.9, top_k=40)
    assert (s.temperature, s.top_p, s.top_k) == (0.3, 0.9, 40)


# ── patch_model_settings 持久化 ───────────────────────────────────────────────

def test_patch_persists_sampling_params(monkeypatch):
    monkeypatch.setattr(model_manager, "_save_config", lambda: None)
    monkeypatch.setattr(
        model_manager, "_models_cache",
        [{"id": "gpt-4o", "owned_by": "openai", "enabled": True}],
    )
    ok = model_manager.patch_model_settings(
        AgentIdentity(agent_id="gpt-4o"),
        {"temperature": 0.3, "top_p": 0.8, "top_k": 20},
    )
    assert ok
    m = next(x for x in model_manager.get_models() if x["id"] == "gpt-4o")
    assert (m["temperature"], m["top_p"], m["top_k"]) == (0.3, 0.8, 20)


def test_patch_clears_param_with_explicit_none(monkeypatch):
    monkeypatch.setattr(model_manager, "_save_config", lambda: None)
    monkeypatch.setattr(
        model_manager, "_models_cache",
        [{"id": "gpt-4o", "owned_by": "openai", "temperature": 0.3}],
    )
    model_manager.patch_model_settings(AgentIdentity(agent_id="gpt-4o"), {"temperature": None})
    m = next(x for x in model_manager.get_models() if x["id"] == "gpt-4o")
    assert m["temperature"] is None  # 顯式 None＝清除回退預設


# ── NativeModelLayer ──────────────────────────────────────────────────────────

async def test_native_layer_fills_absent_params(monkeypatch):
    _patch_native_get_models(monkeypatch, [
        {"id": "gpt-4o", "owned_by": "openai", "temperature": 0.3, "top_p": 0.8, "top_k": 20},
    ])
    req = _req()  # 客戶端未設 temp/top_p/top_k
    assert "temperature" not in req.model_fields_set
    await NativeModelLayer().process(req, {})
    assert (req.temperature, req.top_p, req.top_k) == (0.3, 0.8, 20)


async def test_native_layer_does_not_override_explicit(monkeypatch):
    _patch_native_get_models(monkeypatch, [
        {"id": "gpt-4o", "owned_by": "openai", "temperature": 0.3},
    ])
    req = _req(temperature=0.95)  # 客戶端明確設定
    await NativeModelLayer().process(req, {})
    assert req.temperature == 0.95  # 不被覆蓋


async def test_native_layer_skips_custom(monkeypatch):
    _patch_native_get_models(monkeypatch, [
        {"id": "Alice", "owned_by": "custom", "temperature": 0.3},
    ])
    req = OpenAIChatRequest(model="Alice", messages=[{"role": "user", "content": "hi"}])
    await NativeModelLayer().process(req, {})
    assert req.temperature == 1.0  # schema 預設；custom 由 CustomModelLayer 處理


async def test_native_layer_noop_unknown_model(monkeypatch):
    _patch_native_get_models(monkeypatch, [])
    req = _req()
    await NativeModelLayer().process(req, {})
    assert req.temperature == 1.0


# ── 轉譯器轉發 ─────────────────────────────────────────────────────────────────

def test_claude_converter_forwards_sampling_params():
    anthropic = convert_openai_to_anthropic(_req(temperature=0.3, top_p=0.8, top_k=20))
    assert (anthropic.temperature, anthropic.top_p, anthropic.top_k) == (0.3, 0.8, 20)


def test_gemini_converter_sends_only_output_limits():
    """model-p0（ADR-0241 決定 A）：取樣參數一律不送；3b-U3：generationConfig 只放輸出上限與
    停止字串（請求沒帶就整段不組）。"""
    gemini_req = convert_openai_to_gemini(_req(temperature=0.3, top_p=0.8, top_k=20))
    assert "generationConfig" not in gemini_req
    gemini_req = convert_openai_to_gemini(
        _req(temperature=0.3, top_p=0.8, top_k=20, max_tokens=50, stop="END"))
    assert gemini_req["generationConfig"] == {"maxOutputTokens": 50, "stopSequences": ["END"]}


# ── 複審修復 ───────────────────────────────────────────────────────────────────

def test_convert_to_openai_forwards_top_p_k():
    """複審 #1（High）：Anthropic→OpenAI 轉換須帶 top_p/top_k（預設 UI /messages 路徑）。"""
    req = AnthropicRequest(
        model="gemini-2.5-flash", max_tokens=100,
        messages=[{"role": "user", "content": "hi"}], top_p=0.5, top_k=20,
    )
    out = convert_to_openai(req)
    assert out.top_p == 0.5
    assert out.top_k == 20


def test_anthropic_request_top_p_defaults_none():
    """複審 #4（Med）：AnthropicRequest.top_p 預設改 None，不再對每個 Claude 請求硬塞 1.0。"""
    req = AnthropicRequest(
        model="claude", max_tokens=100, messages=[{"role": "user", "content": "hi"}],
    )
    assert req.top_p is None


def test_patch_skips_sampling_for_non_native(monkeypatch):
    """複審 #8（Low）：取樣參數不持久化到 custom/proxy/soul（避免被忽略的 dead data）。"""
    cache = [{"id": "Alice", "owned_by": "custom", "enabled": True}]
    monkeypatch.setattr(model_manager, "_save_config", lambda: None)
    monkeypatch.setattr(model_manager, "_models_cache", cache)
    model_manager.patch_model_settings(
        AgentIdentity(agent_id="Alice"), {"temperature": 0.3, "enabled": False},
    )
    saved = model_manager._models_cache[0]
    assert "temperature" not in saved  # 取樣參數被略過
    assert saved["enabled"] is False  # enabled 仍生效


# ── Phase 2：Registry 衍生取樣參數能力（provider-aware UI 用） ──────────────────

def test_param_caps_anthropic_caps_temperature_and_supports_top_k():
    editable, supports_top_k, temp_max = registry.model_param_caps("anthropic")
    assert (editable, supports_top_k, temp_max) == (True, True, 1.0)


def test_param_caps_gemini_supports_top_k_full_temperature():
    editable, supports_top_k, temp_max = registry.model_param_caps("google")
    assert (editable, supports_top_k, temp_max) == (True, True, 2.0)


def test_param_caps_openai_no_top_k_full_temperature():
    """OpenAI 相容路徑會 pop top_k → 不支援；temperature 上限 2.0。"""
    editable, supports_top_k, temp_max = registry.model_param_caps("openai")
    assert (editable, supports_top_k, temp_max) == (True, False, 2.0)


def test_param_caps_non_native_not_editable():
    """custom/proxy/touka（自訂模型／代理／靈魂）無 spec → 不可在 ModelsTab 編。"""
    for owner in ("custom", "proxy", "touka", "unknown"):
        editable, supports_top_k, temp_max = registry.model_param_caps(owner)
        assert (editable, supports_top_k, temp_max) == (False, False, 2.0)


# ── 複審 #2：原生判準單一 SSOT（is_native_owner），三處同源、無 allowlist/blocklist 漂移 ──

def test_is_native_owner_matches_registry_specs():
    for owner in ("openai", "anthropic", "google", "xai", "ollama", "litellm", "deepseek"):
        assert registry.is_native_owner(owner) is True
    # 自訂模型/代理/靈魂、以及自訂連線衍生（openrouter…）或推斷（cohere/unknown）皆非原生
    for owner in ("custom", "proxy", "touka", "openrouter", "together", "cohere", "unknown"):
        assert registry.is_native_owner(owner) is False


def test_patch_and_layer_agree_on_non_spec_owner(monkeypatch):
    """複審 #2：owned_by 無 spec（如 openrouter 自訂連線）→ 注入層與持久化皆視為非原生。"""
    # patch_model_settings 不持久化取樣參數（先前 blocklist 會誤存）
    cache = [{"id": "or-x", "owned_by": "openrouter", "enabled": True}]
    monkeypatch.setattr(model_manager, "_save_config", lambda: None)
    monkeypatch.setattr(model_manager, "_models_cache", cache)
    model_manager.patch_model_settings(AgentIdentity(agent_id="or-x"), {"temperature": 0.3})
    assert "temperature" not in model_manager._models_cache[0]


async def test_native_layer_skips_non_spec_owner(monkeypatch):
    """複審 #2：注入層對無 spec 的 owned_by 不套用預設（與 UI 不可編一致）。"""
    _patch_native_get_models(monkeypatch, [
        {"id": "or-x", "owned_by": "openrouter", "temperature": 0.3},
    ])
    req = OpenAIChatRequest(model="or-x", messages=[{"role": "user", "content": "hi"}])
    await NativeModelLayer().process(req, {})
    assert req.temperature == 1.0  # schema 預設；未被注入


# ── 複審 #3：GET /models/{id} 能力旗標與列表端點一致（自 registry 衍生，非 schema 預設） ──

async def test_get_model_endpoint_derives_caps_from_registry(monkeypatch):
    monkeypatch.setattr(
        models_router, "get_model_metadata",
        lambda mid: {"id": "claude-x", "owned_by": "anthropic", "object": "model"},
    )
    info = await models_router.get_model("claude-x", ADMIN)
    assert (info.params_editable, info.supports_top_k, info.temperature_max) == (True, True, 1.0)


# ── 模型設定端點 ──────────────────────────────────────────────────────────────


@pytest.fixture
def settings_page(monkeypatch):
    """模型設定端點接到一份假的模型清單；回 (清單, 通知過的設定, 存檔次數)."""
    models, told, saves = [{"id": "gpt-4o", "owned_by": "openai", "enabled": True}], [], []
    monkeypatch.setattr(models_router._model_manager, "_models_cache", models)
    monkeypatch.setattr(models_router._model_manager, "_save_config", lambda: saves.append(1))
    monkeypatch.setattr(models_router, "notify_config_change", told.append)
    return models, told, saves


async def test_saving_model_settings_stores_only_what_was_sent_and_tells(settings_page):
    """沒送的不動；明確送空值是「清掉」."""
    models, told, saves = settings_page
    models[0].update(temperature=0.4, top_p=0.9)

    await models_router.update_model_settings(
        "gpt-4o", ModelSettingsUpdate(enabled=False, top_p=None), ADMIN
    )

    saved = models_router._model_manager._models_cache[0]
    assert saved.get("top_p") is None
    assert {key: value for key, value in saved.items() if key != "top_p"} == {
        "id": "gpt-4o", "owned_by": "openai", "enabled": False, "temperature": 0.4
    }
    assert (told, saves) == (["models"], [1])


async def test_settings_for_a_model_that_does_not_exist_is_404(settings_page):
    """找不到就說找不到，不是 500，也不通知「已更新」."""
    _models, told, saves = settings_page
    with pytest.raises(ToukaException) as caught:
        await models_router.update_model_settings("nope", ModelSettingsUpdate(enabled=False), ADMIN)
    assert (caught.value.status_code, caught.value.code) == (404, ErrorCode.MODEL_NOT_FOUND)
    assert (told, saves) == ([], [])


async def test_model_settings_that_could_not_be_saved_are_an_error(settings_page, monkeypatch):
    _models, told, _saves = settings_page

    def _full() -> None:
        raise OSError

    monkeypatch.setattr(models_router._model_manager, "_save_config", _full)
    with pytest.raises(ToukaException) as caught:
        await models_router.update_model_settings(
            "gpt-4o", ModelSettingsUpdate(enabled=False), ADMIN
        )
    assert caught.value.code == ErrorCode.SYSTEM_ERROR
    assert told == []


@pytest.mark.parametrize("role", ["normal", "admin"])
def test_only_model_managers_can_change_settings(settings_page, role: str):
    _models, told, _saves = settings_page
    caller = AgentIdentity.for_role(agent_id="someone", role=role, is_human=True)
    app.dependency_overrides[get_verified_identity] = lambda: caller
    try:
        response = TestClient(app).patch("/v1/models/gpt-4o/settings", json={"enabled": False})
    finally:
        app.dependency_overrides.pop(get_verified_identity, None)

    allowed = role == "admin"
    assert response.status_code == (200 if allowed else 403)
    assert models_router._model_manager._models_cache[0]["enabled"] is not allowed
    assert told == (["models"] if allowed else [])


# ── 模型清單：靈魂與模型合在一起 ──────────────────────────────────────────────

_DAY = 86_400


@pytest.fixture
def model_list(monkeypatch):
    """三個來源都換成固定的；回一個函式，給 (代理人, 設定檔裡的模型) 就回 {id: 那一筆}."""
    clock = 1_000 * _DAY
    monkeypatch.setattr(models_manager, "get_current_epoch", lambda: clock)
    monkeypatch.setattr(models_manager.registry, "health_key_missing", lambda who: who == "nokey")

    def _list(agents, saved):
        def _agents():
            if agents is None:
                raise OSError
            return agents

        monkeypatch.setattr(models_manager.agent_service, "get_all_agents", _agents)
        monkeypatch.setattr(model_manager, "_models_cache", saved)
        found = model_manager.get_models()
        assert len({one["id"] for one in found}) == len(found), "同一個不能列兩次"
        return {one["id"]: one for one in found}

    return _list, clock


@pytest.mark.parametrize("saved_as", ["Alice", "ToukaSoulAlice"])
def test_a_soul_is_listed_once_with_its_saved_settings(model_list, saved_as):
    """設定檔裡的舊名（加了前綴）也要對到同一個靈魂，不能多列一個."""
    listing, _clock = model_list
    agents = [
        {"id": "Alice", "name": "Alice", "type": "soul"},
        {"id": "mine", "name": "Mine", "type": "custom", "enabled_tools": ["x"]},
    ]
    found = listing(agents, [{"id": saved_as, "enabled": False, "visibility": "hidden"}])

    assert set(found) == {"Alice", "mine"}
    alice, mine = found["Alice"], found["mine"]
    assert (alice["owned_by"], alice["enabled"], alice["visibility"]) == ("proxy", False, "hidden")
    assert (mine["owned_by"], mine["enabled"], mine["enabled_tools"]) == ("custom", True, ["x"])


def test_a_model_is_offline_after_a_week_or_without_its_key(model_list):
    listing, clock = model_list
    saved = [
        {"id": "seen", "owned_by": "a", "last_seen": clock - 6 * _DAY},
        {"id": "gone", "owned_by": "a", "last_seen": clock - 8 * _DAY},
        {"id": "garbled", "owned_by": "a", "last_seen": "last tuesday"},
        {"id": "never", "owned_by": "a"},
        {"id": "keyless", "owned_by": "nokey", "last_seen": clock},
    ]
    found = listing([], saved)
    assert {name: one["status"] for name, one in found.items()} == {
        "seen": "online", "gone": "offline", "garbled": "offline",
        "never": "online", "keyless": "offline",
    }  # fmt: skip


def test_models_are_still_listed_when_the_souls_cannot_be_read(model_list):
    listing, _clock = model_list
    assert set(listing(None, [{"id": "gpt-4o", "owned_by": "openai"}])) == {"gpt-4o"}


@pytest.mark.parametrize("raw", ["[1, 2]", '"text"', "null", "{half"])
def test_one_broken_custom_model_does_not_hide_every_soul(monkeypatch, raw):
    """設定不是 JSON 物件時當作沒有設定；以前一個壞掉，模型清單裡的靈魂會全部不見."""
    monkeypatch.setattr(agent_module.soul_io, "list_soul_ids", lambda: ["Alice"])
    monkeypatch.setattr(agent_module.custom_io, "list_custom_ids", lambda: ["broken", "fine"])
    files = {"broken": raw, "fine": '{"name": "Fine"}'}
    monkeypatch.setattr(
        "src.services.custom_model_service.custom_io.read_custom_file",
        lambda identity, name: files[identity.agent_id] if name == "config.json" else None,
    )

    agents = {agent["id"]: agent for agent in agent_module.agent_service.get_all_agents()}

    assert agents["Alice"]["type"] == "soul"
    assert agents["fine"]["name"] == "Fine"
    assert "broken" not in agents
