"""批⑤-B 身分主權（E24／E27／E69）：伺服器注入的身分永遠勝過呼叫者/模型輸入。

三條共通型態＝「防護正確但無測驅動真正的消費點」（家族③）：
- E24（ADR-0039；ADR-0245 收緊）：無認證請求一律 401、X-Agent-ID header 不變成身分——原 else 分支只有
  pure helper `_build_guest_context` 被單測，無端點測試證明它真的接上且不採信 header。
- E27（ADR-0046；ADR-0343 PR 4 改指任務清單讀取入口）：讀清單用的身分是存檔綁的那個代理人、
  不帶任何能力，不是呼叫者自身（呼叫者再有權限、帶什麼標頭都一樣）。
- E69（ADR-0119）：tool_executor 的 call_kwargs 把 agent_id/identity 注入在 `**args`
  之後，永遠蓋過模型偽造值——無測餵 args 內 identity 鍵、調 merge 序全綠。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from fastapi.testclient import TestClient
from src.main import app
from src.models.identity import AgentIdentity
from src.models.policy import PolicyDecision
from src.routers import ui_sessions
from src.routers.ui_sessions import _require_authenticated
from src.services.agent_service import agent_service
from src.services.permission_service import permission_service
from src.services.tool_executor import ToolExecutor
from src.utils.async_db import SessionBinding
from src.utils.permission_grants import NameGrant


def _clear() -> None:
    app.dependency_overrides.clear()


# --------------------------------------------------------------------------- #
# E24（ADR-0039；ADR-0245 收緊）：無認證聊天一律 401，忽略 X-Agent-ID
# --------------------------------------------------------------------------- #


def test_unauthenticated_request_rejected_ignoring_x_agent_id(monkeypatch):
    """無認證請求一律 401，X-Agent-ID header 不會變成身分（C3 防提權；ADR-0245 收緊）。

    原本無認證會降級成 Guest 照樣進 pipeline；現在連 pipeline 都進不去。
    把聊天端點的 Depends 換回 get_optional_identity 或讓 header 成為身分 → 非 401／spy 被呼叫 → 紅。
    """
    captured: dict[str, Any] = {}

    async def _spy(request, ctx, is_anthropic=True):
        captured["ctx"] = ctx
        return {"ok": True}

    monkeypatch.setattr("src.routers.proxy.process_proxy_request", _spy)
    monkeypatch.setattr(
        "src.services.identity_router.is_request_from_trusted_local", lambda _request: False
    )
    app.state.context = {}
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(
            "/v1/messages",
            json={"model": "ToukaSoul", "messages": [{"role": "user", "content": "hi"}]},
            headers={"X-Agent-ID": "Owner"},  # 攻擊者嘗試冒充特權 agent
        )
        assert resp.status_code == 401, resp.text
        assert resp.json()["detail"]["code"] == "AUTH_INVALID_TOKEN"
        assert captured == {}  # 沒進 pipeline
    finally:
        _clear()


# --------------------------------------------------------------------------- #
# E27（ADR-0046；ADR-0343 PR 4）：讀清單用存檔綁的代理人、不帶能力的身分
# --------------------------------------------------------------------------- #


def test_task_list_is_read_with_the_bound_agents_plain_identity(monkeypatch):
    """人類 admin 帶 X-Touka-Soul-ID: DispatchAgent 讀一段綁 Alice 的對話：用的是 Alice、不帶能力。

    把讀清單的身分改成呼叫者（或照標頭換人）→ 紅。
    """
    captured: dict[str, Any] = {}

    class _SpyManager:
        async def get_current_mission(self, identity, target_agent_id=None, *, conversation=None):
            captured["identity"] = identity
            captured["conversation"] = conversation

    async def binding(_session_id: str) -> SessionBinding:
        return SessionBinding("Alice", None)

    monkeypatch.setattr(ui_sessions.session_service, "session_binding", binding)
    monkeypatch.setattr(agent_service, "identify_agent", lambda value: {"agent_id": value})
    monkeypatch.setattr(ui_sessions, "MissionManager", lambda: _SpyManager())
    admin = AgentIdentity.for_role("admin-human", "admin", is_human=True)
    app.dependency_overrides[_require_authenticated] = lambda: admin
    try:
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.get(
            "/v1/ui/sessions/chat/task-list", headers={"X-Touka-Soul-ID": "DispatchAgent"}
        )
        assert resp.status_code == 200, resp.text
        target = captured["identity"]
        assert target.agent_id == "Alice"  # 存檔綁的那個，不是呼叫者、不是標頭
        assert target.is_privileged() is False
        assert target.capabilities == []
        assert captured["conversation"] == "chat"
    finally:
        _clear()


# --------------------------------------------------------------------------- #
# E69（ADR-0119）：tool_executor call_kwargs 伺服器鍵在 **args 之後 → 蓋過模型偽造
# --------------------------------------------------------------------------- #


async def test_executor_server_identity_overrides_model_forged_args(monkeypatch):
    """executor 注入的 agent_id/identity 在 `**args` 之後，永遠蓋過模型偽造值。

    模型在 tool args 裡塞 agent_id/identity（冒充）；把 :494 的 merge 序反轉
    （`**args` 移到伺服器鍵之後）→ 工具收到偽造身分 → 紅。
    """
    # 政策閘在身分主權上游、非本測標的——固定 ALLOW（同 test_vault_jail_executor_wiring 慣例）
    monkeypatch.setattr(
        permission_service,
        "evaluate_policy",
        lambda _ctx: PolicyDecision(effect="ALLOW", reason="test-allow"),
    )

    captured: dict[str, Any] = {}

    async def _probe(**kwargs):
        captured.update(kwargs)
        return "ok"

    real = AgentIdentity.for_role(agent_id="RealAgent", role="Base", is_human=False)
    grants = permission_service.resolve_grants(real.agent_role)
    monkeypatch.setattr(
        permission_service,
        "resolve_grants",
        lambda _role: replace(grants, tools=NameGrant.from_lists(["probe_tool"])),
    )
    executor = ToolExecutor(
        protocol_manager=None,
        tool_registry={"probe_tool": _probe},
        memory_tool_registry={},
        plugin_registry={},
        enforce_advertised=False,
    )
    queue: asyncio.Queue = asyncio.Queue()
    await executor.execute_to_queue(
        "probe_tool",
        # 模型偽造 agent_id/identity；real_arg 是合法參數
        {"agent_id": "ForgedOwner", "identity": "FORGED", "real_arg": "keep-me"},
        "req-sov",
        {"identity": real, "auth_level": "Manual", "session_id": None},
        queue,
    )

    assert captured["agent_id"] == "RealAgent"  # 伺服器注入勝出，非 ForgedOwner
    assert captured["identity"] is real  # 真身分物件，非 "FORGED" 字串
    assert captured["real_arg"] == "keep-me"  # 合法 args 仍保留
