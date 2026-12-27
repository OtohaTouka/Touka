"""一般帳號切成自己的靈魂，不會多出管理權，也碰不到別人的靈魂（ADR-0377 A 段）。

身分走真的解析：請求帶 ``X-Agent-ID``，經 ``get_verified_identity`` 切成靈魂；只有「驗卡」換成
假的駕駛員。靈魂的角色照出貨的 ``identity_map.json.example`` 算（靈魂是 Owner）。

- 全系統設定、紀錄、記憶、模型、技能、MCP 的 58 個端點：靈魂身分一律擋下，或只看得到自己。
- 兩個人共同擁有一個靈魂時，切成它只能碰「擁有它的每個人都有」的靈魂。
- 每一位主人都要有最近的 ``last_active_at``：沒有的話 ``is_owner`` 會先拒絕，擋下的原因就不是
  這裡要測的那一個。所以每個 403 之前，都先看到同一個呼叫對共同的靈魂 ``Z`` 是 200。

只掛依賴就擋的端點，處理函式換成假的（回 200）：還沒擋的時候也不會真的動模型、網路或設定檔。
全部在 ``tmp_path`` 的 data 根裡，不碰 data/。
"""

from __future__ import annotations

import ast
import inspect
import json
import re
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, create_autospec

import pytest
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from memory_server import tools as memory_tools
from memory_server.services import manager as memory_manager_module
from memory_server.services.legacy_sync import LegacySyncService
from src.core.exceptions import ErrorCode, ToukaException
from src.main import app
from src.middleware.layers.monitor import MonitorLayer
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.user import User
from src.routers import debug, group_settings, mcp
from src.services import authorization_gateway as gateway
from src.services.auth_service import AuthService
from src.services.identity_router import get_verified_identity
from src.services.identity_service import identity_service
from src.services.permission_service import permission_service
from src.services.soul_service import soul_service
from src.utils.time_utils import get_current_epoch

_REPO = Path(__file__).resolve().parents[2]
_EXAMPLE_MAP = _REPO / "ToukaProxy" / "config" / "identity_map.json.example"
_ROUTERS = _REPO / "ToukaProxy" / "src" / "routers"

DENIED = ErrorCode.AUTH_PERMISSION_DENIED.value
ADMIN_ONLY = ErrorCode.AUTH_ADMIN_REQUIRED.value

OWN = "zzSwitchOwn"  # 只有一般帳號 A 有
SHARED = "zzSwitchShared"  # A 和管理員都有（X）
SHARED_TOO = "zzSwitchSharedToo"  # A 和管理員都有（Z：對照組）
ADMINS = "zzSwitchAdmins"  # 只有管理員有（Y）
NOBODYS = "zzSwitchNobodys"  # 沒有主人
SOULS = (OWN, SHARED, SHARED_TOO, ADMINS, NOBODYS)

HUMAN = AgentIdentity.for_role(
    "human-a", "normal", is_human=True, owned_agents=[OWN, SHARED, SHARED_TOO]
)
ADMIN = AgentIdentity.for_role(
    "human-admin", "admin", is_human=True, owned_agents=[SHARED, SHARED_TOO, ADMINS]
)
DEBUGGER = AgentIdentity.for_role("DebugAgent", "Debugger")
_DRIVERS = {"card-a": HUMAN, "card-admin": ADMIN}

# ── 58 個端點（路徑是 ``/v1`` 底下的）────────────────────────────────────────────
DEPENDS_PRIVILEGED = [
    ("GET", "/autonomy"),
    ("GET", "/autonomy/reviewer-models"),
    ("POST", "/autonomy"),
    ("GET", "/ui/connections"),
    ("POST", "/ui/connections"),
    ("GET", "/ui/connections/status"),
    ("GET", "/ui/custom_models"),
    ("GET", "/ui/custom_models/{}"),
    ("POST", "/ui/custom_models/{}"),
    ("POST", "/ui/custom_models/{}/rename"),
    ("DELETE", "/ui/custom_models/{}"),
    ("GET", "/identity"),
    ("GET", "/identity/agents"),
    ("GET", "/mcp/list"),
    ("POST", "/mcp/{}/restart"),
    ("GET", "/mcp/{}/tools"),
    ("GET", "/mcp/{}/resources"),
    ("GET", "/mcp/{}/resource-templates"),
    ("POST", "/mcp/{}/resources/read"),
    ("GET", "/mcp/{}/prompts"),
    ("POST", "/mcp/{}/prompts/get"),
    ("GET", "/mcp/ui/config"),
    ("POST", "/mcp/ui/config"),
    ("GET", "/mcp/{}/isolation"),
    ("PUT", "/mcp/{}/isolation"),
    ("GET", "/mcp/hub"),
    ("POST", "/mcp/hub/sync"),
    ("POST", "/models/refresh"),
    ("PATCH", "/models/{}/settings"),
    ("DELETE", "/models/{}"),
    ("POST", "/models/{}/health"),
    ("GET", "/skills/list"),
    ("GET", "/skills/{}/export"),
    ("GET", "/skills/catalog"),
    ("GET", "/skills/{}"),
    ("POST", "/skills"),
    ("DELETE", "/skills/{}"),
]
DEPENDS_ADMIN = [
    ("GET", "/bots"),
    ("POST", "/bots"),
    ("POST", "/creation/skill"),
    ("POST", "/creation/mcp"),
    ("POST", "/creation/scaffold"),
    ("GET", "/feedback/recent"),
    ("POST", "/skills/install"),
    ("POST", "/skills/catalog/install"),
]
CALLS_PRIVILEGED = [
    ("POST", "/debug/scorecard/run"),
    ("GET", "/debug/scorecard/stream/{}"),
    ("GET", "/memory/list"),
    ("GET", "/logs"),
    ("GET", "/system_logs"),
    ("GET", "/logs/recent"),
    ("GET", "/logs/proxy"),
]
CALLS_ADMIN = [("POST", "/debug/reset")]
OWN_CHECK = [
    ("GET", "/debug/tools"),
    ("POST", "/debug/execute"),
    ("GET", "/souls"),
    ("POST", "/group/whitelist"),
    ("POST", "/mcp/hub/install"),
]
FAMILIES = (DEPENDS_PRIVILEGED, DEPENDS_ADMIN, CALLS_PRIVILEGED, CALLS_ADMIN, OWN_CHECK)
ENDPOINTS = [endpoint for family in FAMILIES for endpoint in family]
NOT_A_REFUSAL = {("GET", "/debug/tools"), ("GET", "/souls")}  # 這兩個回 200，內容縮小
ADMIN_CODE = {
    *DEPENDS_ADMIN, *CALLS_ADMIN, ("POST", "/group/whitelist"), ("POST", "/mcp/hub/install"),
}  # fmt: skip
STUBBED = {*DEPENDS_PRIVILEGED, *DEPENDS_ADMIN}  # 只掛依賴就擋：處理函式換成假的
HUMAN_ONLY = ("PUT", "/mcp/{}/isolation")
# 真的會跑到處理函式的：寫對的本文（其他的不用本文，或處理函式是假的）
BODIES: dict[tuple[str, str], Any] = {
    ("POST", "/debug/scorecard/run"): {"model": "zz-no-such-model"},
    ("POST", "/debug/reset"): {"confirm": True, "confirm_agent_id": "DebugAgent"},
    ("POST", "/debug/execute"): {"tool_name": "read"},
    ("POST", "/group/whitelist"): {},
    ("POST", "/mcp/hub/install"): {"hub_id": "zz-hub"},
}


def _name(endpoint: tuple[str, str]) -> str:
    return " ".join(endpoint)


def _code(response: Any) -> str | None:
    try:
        return response.json()["detail"]["code"]
    except (ValueError, KeyError, TypeError):
        return None


# ── 沙盒 ──────────────────────────────────────────────────────────────────────
def _write_map(**overrides: dict[str, Any]) -> None:
    document = json.loads(_EXAMPLE_MAP.read_text(encoding="utf-8"))
    document["agent_overrides"] |= overrides
    permission_service.identity_path.write_text(json.dumps(document), encoding="utf-8")
    permission_service.reload_all()


@pytest.fixture
def example_map():
    """沙盒的 identity_map 換成出貨範本（靈魂是 Owner）；測完放回原本的."""
    target = permission_service.identity_path
    original = target.read_bytes() if target.exists() else None
    _write_map()
    yield
    if original is None:
        target.unlink(missing_ok=True)
    else:
        target.write_bytes(original)
    permission_service.reload_all()


def _user(identity: AgentIdentity) -> User:
    now = int(get_current_epoch())
    return User(
        id=identity.agent_id, email=f"{identity.agent_id}@example.com", hashed_password="x",
        role=identity.human_role, owned_agents=list(identity.owned_agents), last_active_at=now,
    )  # fmt: skip


@pytest.fixture
def world(monkeypatch, zone_data_root, example_map) -> Path:
    """五個靈魂、兩位最近都有上線的主人；驗卡回假的駕駛員。回 data 根."""
    monkeypatch.setattr(soul_service, "_soul_names", None)  # 單例的名稱快取不跨測試
    for name in SOULS:
        folder = zone_data_root / "soul" / name
        folder.mkdir(parents=True)
        (folder / "config.json").write_text(json.dumps({"is_toukasoul": True}), "utf-8")
        (folder / "soul.md").write_text(f"persona of {name}", "utf-8")
    users = [_user(HUMAN), _user(ADMIN)]
    monkeypatch.setattr(AuthService, "get_all_users", lambda _self: users)
    monkeypatch.setattr(identity_service, "verify_token", _DRIVERS.get)
    context = {
        "builtin_tools_schema": [{"type": "function", "function": {"name": "zz_probe"}}],
        "protocol_manager": SimpleNamespace(get_all_tools=AsyncMock(return_value=[])),
    }
    monkeypatch.setattr(app.state, "context", context, raising=False)
    monkeypatch.setattr(
        debug.context_snapshot_service, "get_context_snapshot", AsyncMock(return_value={"ok": 1})
    )
    monkeypatch.setattr(
        debug.context_snapshot_service, "render_snapshot_markdown", lambda _snapshot: "# snapshot"
    )
    return zone_data_root


def _ask(
    method: str, path: str, *, card: str = "card-a", soul: str | None = OWN, **kwargs: Any
) -> Any:
    """帶卡片送一個請求；``soul`` 是要切成的靈魂."""
    headers = {"Authorization": f"Bearer {card}"} if card else {}
    if soul is not None:
        headers["X-Agent-ID"] = soul
    client = TestClient(app, raise_server_exceptions=False)
    return client.request(method, f"/v1{path}", headers=headers, **kwargs)


def _route(method: str, template: str) -> APIRoute:
    for route in app.routes:
        if not isinstance(route, APIRoute) or method not in (route.methods or ()):
            continue
        if re.sub(r"\{[^}]+\}", "{}", route.path) == f"/v1{template}":
            return route
    pytest.fail(f"no such endpoint: {method} /v1{template}")


def _stub_handler(monkeypatch, endpoint: tuple[str, str]) -> None:
    """處理函式換成回 200 的；依賴（閘門）照真的跑."""
    dependant = _route(*endpoint).dependant

    async def _reached_async(**_values: Any) -> JSONResponse:
        return JSONResponse({"reached": True})

    def _reached(**_values: Any) -> JSONResponse:
        return JSONResponse({"reached": True})

    is_async = inspect.iscoroutinefunction(dependant.call)
    monkeypatch.setattr(dependant, "call", _reached_async if is_async else _reached)


@pytest.fixture
def effects(monkeypatch, tmp_path) -> dict[str, AsyncMock]:
    """真的會跑的處理函式，後面那一步都換成替身；回傳「不能被叫到」的那些."""
    spies = {
        "reset": AsyncMock(return_value=SimpleNamespace(to_dict=dict)),
        "scorecard": AsyncMock(return_value={}),
        "execute": AsyncMock(return_value="ran"),
        "install": AsyncMock(return_value={"status": "not_found"}),
    }
    monkeypatch.setattr(debug, "reset_debug_agent_data", spies["reset"])
    monkeypatch.setattr(debug, "run_scorecard", spies["scorecard"])
    monkeypatch.setattr(debug, "_scorecard_runner", lambda *_a, **_k: None)
    monkeypatch.setattr(debug, "_scorecard_jobs", {})
    monkeypatch.setattr(debug.scorecard_formatter, "to_json", lambda _card: {})
    monkeypatch.setattr(debug.ToolExecutor, "execute_to_queue", spies["execute"])
    monkeypatch.setattr(mcp.MCPHubService, "install", spies["install"])
    monkeypatch.setattr(
        group_settings, "_get_whitelist_path", lambda: str(tmp_path / "whitelist.json")
    )
    monkeypatch.setattr(group_settings, "notify_config_change", lambda _what: None)

    def _no_memory() -> None:
        raise ImportError  # 端點當成沒有接記憶，回空清單

    monkeypatch.setattr(memory_tools, "get_manager", _no_memory)
    return spies


def _call(monkeypatch, endpoint: tuple[str, str], **who: Any) -> Any:
    """叫一個端點；只掛依賴的先把處理函式換掉."""
    if endpoint in STUBBED:
        _stub_handler(monkeypatch, endpoint)
    method, template = endpoint
    body = BODIES.get(endpoint)
    extra = {} if body is None else {"json": body}
    return _ask(method, template.replace("{}", "zz1"), **extra, **who)


# ── 58 個端點 ────────────────────────────────────────────────────────────────
def test_every_endpoint_is_listed_once():
    assert [len(family) for family in FAMILIES] == [37, 8, 7, 1, 5]
    assert len(set(ENDPOINTS)) == 58
    refused = [e for e in ENDPOINTS if e not in NOT_A_REFUSAL]
    codes = Counter(ADMIN_ONLY if e in ADMIN_CODE else DENIED for e in refused)
    assert codes == {ADMIN_ONLY: 11, DENIED: 45}


@pytest.mark.parametrize(
    "endpoint", [e for e in ENDPOINTS if e not in NOT_A_REFUSAL], ids=_name
)
def test_a_soul_is_refused(monkeypatch, world, effects, endpoint):
    response = _call(monkeypatch, endpoint)
    assert (response.status_code, _code(response)) == (
        403,
        ADMIN_ONLY if endpoint in ADMIN_CODE else DENIED,
    )
    assert [name for name, spy in effects.items() if spy.await_count] == []


def test_a_soul_sees_no_debug_tools(world):
    response = _ask("GET", "/debug/tools")
    assert (response.status_code, response.json()) == (200, {"tools": []})


def test_a_soul_only_lists_itself(world):
    response = _ask("GET", "/souls")
    assert response.status_code == 200
    assert [soul["id"] for soul in response.json()["souls"]] == [OWN]


@pytest.mark.parametrize(("path", "body"), [("/mcp/hub/install", {}), ("/group/whitelist", [])])
def test_a_broken_body_is_still_a_422(world, effects, path, body):
    """這兩個在函式裡才檢查身分：本文寫錯照舊先回 422."""
    assert _ask("POST", path, json=body).status_code == 422


# ── 靈魂被指派成 Debugger ─────────────────────────────────────────────────────
@pytest.mark.parametrize(
    "endpoint",
    [
        ("GET", "/autonomy"),
        ("GET", "/ui/connections"),
        ("GET", "/memory/list"),
        ("GET", "/logs/proxy"),
        ("POST", "/debug/execute"),
    ],
    ids=_name,
)
def test_a_debugger_soul_does_not_lift_its_owner(monkeypatch, world, effects, endpoint):
    _write_map(**{OWN: {"role": "Debugger", "capabilities": []}})
    response = _call(monkeypatch, endpoint)
    assert (response.status_code, _code(response)) == (403, DENIED)
    effects["execute"].assert_not_awaited()


async def test_the_same_soul_keeps_its_tools_in_chat(world):
    """對照組：網頁聊天不走切換那條路，指派成 Debugger 的靈魂工具照舊."""
    _write_map(**{OWN: {"role": "Debugger", "capabilities": []}})
    request = SimpleNamespace(model=OWN, messages=[{"role": "user", "content": "hi"}])
    ctx = PipelineContext(identity=HUMAN, agent_id=HUMAN.agent_id, headers={}, request_id="r1")
    await MonitorLayer().process(request, ctx)
    soul = ctx["identity"]
    assert (soul.agent_id, soul.agent_role) == (OWN, "Debugger")
    debugger = AgentIdentity.for_role(OWN, "Debugger")
    assert permission_service.get_allowed_tools(soul) == permission_service.get_allowed_tools(
        debugger
    )


# ── 共同擁有的靈魂 ───────────────────────────────────────────────────────────
@pytest.fixture
def legacy_sync(monkeypatch, tmp_path) -> Any:
    """舊對話統計背後的服務換成替身."""
    sync = create_autospec(LegacySyncService, instance=True)
    store = SimpleNamespace(
        get_stats=lambda: {"message_count": 1, "session_count": 1}, db_path=tmp_path / "x.db"
    )
    sync.get_store.return_value = store
    sync.file_status.return_value = {"processed": 0, "pending": 0}
    sync.sync_all_json_to_db.return_value = {"synced": 1, "errors": 0}
    manager = SimpleNamespace(get_legacy_sync_service=lambda: sync)
    monkeypatch.setattr(memory_manager_module, "MemoryManager", lambda: manager)
    return sync


def _touch(action: str, soul: str) -> Any:
    """切成共同擁有的 X，對另一個靈魂做一件事."""
    if action == "snapshot":
        return _ask("GET", "/debug/context-snapshot", soul=SHARED, params={"agent_id": soul})
    if action == "export":
        path = "/debug/context-snapshot/export"
        return _ask("GET", path, soul=SHARED, params={"agent_id": soul})
    if action == "edit":
        return _ask("POST", f"/souls/{soul}", soul=SHARED, json={"persona": "changed"})
    if action == "stats":
        return _ask("GET", f"/stats/legacy/{soul}", soul=SHARED)
    return _ask("POST", f"/stats/legacy/{soul}/sync", soul=SHARED)


@pytest.mark.parametrize("action", ["snapshot", "export", "edit", "stats", "sync"])
def test_a_shared_soul_only_reaches_what_every_owner_has(world, legacy_sync, action):
    allowed = _touch(action, SHARED_TOO)  # 兩位主人都有的：先看到真的過得去
    assert allowed.status_code == 200, allowed.text
    snapshots = debug.context_snapshot_service.get_context_snapshot
    snapshots.reset_mock()
    legacy_sync.reset_mock()

    refused = _touch(action, ADMINS)  # 只有管理員有的
    assert (refused.status_code, _code(refused)) == (403, DENIED)
    snapshots.assert_not_awaited()
    legacy_sync.get_store.assert_not_called()
    legacy_sync.sync_all_json_to_db.assert_not_called()
    assert (world / "soul" / ADMINS / "soul.md").read_text("utf-8") == f"persona of {ADMINS}"
    assert not (world / "snapshots" / f"{ADMINS}.md").exists()


@pytest.mark.parametrize("action", ["snapshot", "export", "edit"])
def test_a_shared_soul_still_works_on_itself(world, action):
    assert _touch(action, SHARED).status_code == 200


@pytest.mark.parametrize(
    ("caller", "target", "allowed"),
    [
        (SHARED, ADMINS, False),
        (SHARED, SHARED_TOO, True),
        (SHARED, SHARED, True),
        (NOBODYS, SHARED, False),
        (OWN, SHARED, True),
        (SHARED, OWN, False),  # 管理員沒有 OWN：看不出是哪一位主人，不行
    ],
)
def test_the_own_soul_rule(world, caller, target, allowed):
    """不經過 ``is_owner``：只看這一條規則本身."""
    who = AgentIdentity.for_role(caller, "Owner")
    soul = AgentIdentity.for_role(target, "Owner")
    assert gateway.shares_human_owner(soul, who) is allowed
    if allowed:
        gateway.require_own_soul(who, soul)
        return
    with pytest.raises(ToukaException) as refused:
        gateway.require_own_soul(who, soul)
    assert refused.value.code is ErrorCode.AUTH_PERMISSION_DENIED


@pytest.mark.parametrize("who", [ADMIN, DEBUGGER], ids=["admin", "debugger"])
def test_the_own_soul_rule_is_only_for_souls(world, who):
    gateway.require_own_soul(who, AgentIdentity.for_role(ADMINS, "Owner"))


# ── 內容快照 ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("target", [NOBODYS, "DebugAgent"])
@pytest.mark.parametrize("path", ["/debug/context-snapshot", "/debug/context-snapshot/export"])
def test_no_snapshot_of_a_soul_nobody_owns(world, path, target):
    assert _ask("GET", path, params={"agent_id": OWN}).status_code == 200
    response = _ask("GET", path, params={"agent_id": target})
    assert (response.status_code, _code(response)) == (403, DENIED)


def test_a_soul_cannot_ask_for_the_last_payload(world):
    """最後送出的內容照靈魂找，不分是誰開口的：共同擁有時會看到別人的對話."""
    params: dict[str, Any] = {"agent_id": SHARED}
    plain = _ask("GET", "/debug/context-snapshot", soul=SHARED, params=params)
    assert plain.status_code == 200
    params["include_last_payload"] = True
    response = _ask("GET", "/debug/context-snapshot", soul=SHARED, params=params)
    assert (response.status_code, _code(response)) == (403, DENIED)


# ── 對照組：管理員、首裝的除錯身分 ─────────────────────────────────────────────
@pytest.mark.parametrize("soul", [None, SHARED], ids=["himself", "as-a-soul"])
def test_the_admin_passes_every_gate(monkeypatch, world, effects, soul):
    refused = [
        _name(endpoint)
        for endpoint in ENDPOINTS
        if _call(monkeypatch, endpoint, card="card-admin", soul=soul).status_code in (401, 403)
    ]
    assert refused == []
    tools = _ask("GET", "/debug/tools", card="card-admin", soul=soul).json()["tools"]
    assert [tool["function"]["name"] for tool in tools] == ["zz_probe"]


@pytest.mark.parametrize("soul", [None, SHARED], ids=["himself", "as-a-soul"])
def test_the_admin_still_reads_the_last_payload(world, soul):
    params = {"agent_id": SHARED, "include_last_payload": True}
    path = "/debug/context-snapshot"
    assert _ask("GET", path, card="card-admin", soul=soul, params=params).status_code == 200


def test_the_admin_lists_every_soul(world):
    souls = _ask("GET", "/souls", card="card-admin", soul=None).json()["souls"]
    assert {soul["id"] for soul in souls} == set(SOULS)


def test_the_first_run_debugger_keeps_its_gates(monkeypatch, world, effects):
    """系統還沒有人認領時的除錯身分：過 46 個、``GET /souls`` 看得到全部，另外 12 個照舊擋."""
    app.dependency_overrides[get_verified_identity] = lambda: DEBUGGER
    try:
        refused = {
            endpoint
            for endpoint in ENDPOINTS
            if _call(monkeypatch, endpoint, card="", soul=None).status_code == 403
        }
        souls = _ask("GET", "/souls", card="", soul=None).json()["souls"]
    finally:
        app.dependency_overrides.pop(get_verified_identity, None)
    assert refused == ADMIN_CODE | {HUMAN_ONLY}
    assert {soul["id"] for soul in souls} == set(SOULS)
    effects["reset"].assert_not_awaited()


def test_a_real_first_run_card_still_opens_debug_but_not_reset(monkeypatch, world, effects):
    for reader in ("_read_users", "get_all_users"):  # 還沒有人認領（別的測試可能留下使用者）
        monkeypatch.setattr(AuthService, reader, lambda _self: [])
    logs = _ask("GET", "/logs/recent", card="", soul=None)
    assert logs.status_code == 200, logs.text
    reset = _ask("POST", "/debug/reset", card="", soul=None, json=BODIES["POST", "/debug/reset"])
    assert reset.status_code == 403
    effects["reset"].assert_not_awaited()


# ── 原始碼：以後新的端點也不能拿「靈魂主人」當管理權 ──────────────────────────────
_OWNER_CHECKS = {"is_privileged", "is_owner_or_admin"}
_ALLOWED_OWNER_CHECKS = {
    ("chat_upload.py", "upload_chat_file"),  # 只寫自己的，或查過能用的靈魂的空間
    ("debug.py", "get_context_snapshot"),  # 後面另外查是不是自己的靈魂
    ("debug.py", "export_context_snapshot"),
    ("souls.py", "update_soul"),
}


def test_routers_do_not_treat_a_soul_as_an_administrator():
    found = set()
    for path in sorted(_ROUTERS.rglob("*.py")):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Attribute) and node.attr in _OWNER_CHECKS:
                    found.add((path.name, function.name))
    assert found == _ALLOWED_OWNER_CHECKS


def test_the_owner_or_admin_gate_is_gone():
    assert not hasattr(gateway, "require_owner_or_admin")


@pytest.mark.parametrize("endpoint", DEPENDS_ADMIN, ids=_name)
def test_admin_endpoints_depend_on_the_admin_gate(endpoint):
    calls = {dependant.call for dependant in _route(*endpoint).dependant.dependencies}
    assert gateway.require_admin_authority in calls


def test_the_three_checked_inside_use_the_admin_gate():
    assert debug._require_reset_role is gateway.require_admin_authority
    for function in (group_settings.update_whitelist, mcp.install_mcp_from_hub):
        assert "require_admin_authority(identity)" in inspect.getsource(function)
