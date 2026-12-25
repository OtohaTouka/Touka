"""寫進全系統技能與 MCP 設定的工具：主人裡有一般帳號的靈魂不能用（ADR-0377 決定 14）.

擋下的都經真的執行器跑；帳號、建立引擎、審查員與核准視窗是替身，設定檔在暫存資料夾。
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import SYSTEM_AGENT_IDS, AgentIdentity
from src.models.safety import AuthPoliciesConfig
from src.models.user import User
from src.services import authorization_gateway
from src.services import tool_executor as executor_module
from src.services.approval_service import approval_service
from src.services.permission_service import permission_service
from src.services.tool_executor import ToolExecutor
from src.tools.builtin import creation, evolution, system, tool_registry
from src.utils.presence import TURN_PRESENCE

from tests.support.presence import fresh
from tests.support.session_db import empty_session_db as empty_session_db

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.usefixtures("empty_session_db")

_REPO = Path(__file__).resolve().parents[2]
_POLICY = AuthPoliciesConfig.model_validate(
    json.loads(
        (_REPO / "ToukaProxy/config/auth_policies.json.example").read_text(encoding="utf-8")
    )
)
_SOUL = AgentIdentity.for_role(agent_id="Alice", role="Owner", is_human=False)
_CALLS: dict[str, dict[str, Any]] = {
    "create_skill": {"id": "probe", "description": "d"},
    "create_mcp": {"name": "probe", "command": "python"},
    "scaffold_mcp": {"name": "probe", "tools": [{"name": "ping"}]},
    "request_mcp_creation": {"skill_id": "probe"},
    "request_skill_install": {"skill_id": "weather"},
}
_MODES = ["Manual", "Auto", "YOLO"]


def _user(role: str, owned: list[str], name: str | None = None) -> User:
    name = name or role
    return User(
        id=name, email=f"{name}@example.com", hashed_password="x", role=role, owned_agents=owned
    )


_SHARED = [_user("admin", ["Alice"]), _user("normal", ["Alice"])]
_BLOCKED = {
    "general_account": [_user("admin", ["Bob"]), _user("normal", ["Alice"])],
    "shared_with_admin": _SHARED,
    "nobody": [_user("admin", ["Bob"])],
}


def _owned_by(monkeypatch: pytest.MonkeyPatch, users: list[User]) -> None:
    monkeypatch.setattr(authorization_gateway.AuthService, "get_all_users", lambda _self: users)


class _Outside:
    """碰得到外面的東西全換成替身：建立引擎、兩個核准視窗、審查員、寫設定檔."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, config: Path) -> None:
        self.reached: list[str] = []
        for name in ("create_skill", "create_mcp", "scaffold_and_create_mcp"):
            monkeypatch.setattr(creation.creation_api, name, self._stop(name))
        monkeypatch.setattr(creation, "launch_context", AsyncMock(return_value=None))
        for module in (evolution, system):
            monkeypatch.setattr(module, "request_approval", self._window(module.__name__))
        monkeypatch.setattr(executor_module.auto_reviewer, "review", self._stop("reviewer"))
        market = {
            "weather": {
                "id": "weather", "name": "Weather", "description": "d", "permissions": [],
                "mcp_config": {"command": "python", "args": []},
            }
        }  # fmt: skip
        (config / "skill_market.json").write_text(json.dumps({"skills": market}), encoding="utf-8")
        self.servers = config / "server_config.json"
        self.servers.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
        monkeypatch.setattr(system.config_utils, "CONFIG_DIR", config)
        monkeypatch.setattr(system, "get_config_dir", lambda: config)

    def _stop(self, name: str) -> Any:
        async def reached(*_a: Any, **_kw: Any) -> Any:
            self.reached.append(name)
            raise LookupError(name)

        return reached

    def _window(self, name: str) -> Any:
        async def window(**_kw: Any) -> tuple[bool, dict[str, Any]]:
            self.reached.append(name)
            return False, {}

        return window


@pytest.fixture
def outside(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, zone_data_root: Path) -> _Outside:
    guard = evolution.EvolutionPathGuard
    guard.mkdir_tool("probe")
    for name, text in (("server.py", "print('hi')"), ("requirements.txt", ""), ("spec.json", "{}")):
        guard.write_tool_file("probe", name, text)
    config = tmp_path / "config"
    config.mkdir()
    return _Outside(monkeypatch, config)


@pytest.fixture(autouse=True)
def _clean_broker() -> Iterator[None]:
    approval_service.reset_for_test()
    yield
    approval_service.reset_for_test()


async def _run(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    mode: str,
    args: dict[str, Any] | None = None,
    identity: AgentIdentity = _SOUL,
) -> tuple[str, list[str]]:
    """經真的執行器跑一次，有人在場；跳卡就拒絕。回（結果, 送到畫面的事件種類）."""
    monkeypatch.setattr(permission_service, "evaluate_policy", _POLICY.evaluate)
    executor = ToolExecutor(
        protocol_manager=None, tool_registry=dict(tool_registry), memory_tool_registry={},
        enforce_advertised=False,
    )  # fmt: skip
    ctx = {
        "identity": identity, "auth_level": mode, "session_id": "s-system",
        "resumable_stream": True, TURN_PRESENCE: fresh(),
    }  # fmt: skip
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    async with asyncio.timeout(15):
        call = executor.execute_to_queue(name, args or _CALLS[name], "r", ctx, queue)
        task = asyncio.create_task(call)
        while not task.done():
            for exec_id in list(approval_service._pending):
                await approval_service.resolve(exec_id, approved=False, resolver="tester")
            await asyncio.sleep(0.005)
    events = []
    while not queue.empty():
        if (event := queue.get_nowait()) is not None:
            events.append(str(event.get("type")))
    return task.result(), events


def _refused(result: str, reason: str = "admins_only") -> None:
    body = json.loads(result)
    unread = reason == "owners_unread"
    assert body["error_class"] == ("internal_error" if unread else "permission_denied")
    assert body["reason"] == reason


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("owners", _BLOCKED)
@pytest.mark.parametrize("name", _CALLS)
async def test_refused_before_anyone_is_asked(monkeypatch, outside, name, owners, mode):
    _owned_by(monkeypatch, _BLOCKED[owners])

    result, events = await _run(monkeypatch, name, mode)

    # 沒有主人的靈魂只有管理員碰得到，要另外說怎麼處理
    _refused(result, "soul_without_owner" if owners == "nobody" else "admins_only")
    assert "tool_approval_request" not in events
    assert outside.reached == []
    assert json.loads(outside.servers.read_text(encoding="utf-8")) == {"mcpServers": {}}


@pytest.mark.parametrize("name", _CALLS)
async def test_the_tool_itself_checks_too(monkeypatch, outside, name):
    """演化工具會直接呼叫部署那一步；三個建立工具等核准時，主人也可能換過。"""
    _owned_by(monkeypatch, _SHARED)

    result = await tool_registry[name](**_CALLS[name], identity=_SOUL, _interactive=True)

    _refused(result)
    assert outside.reached == []


_BUILD_TOOL = "evolution_implement_and_verify"
_BUILD = {
    "skill_id": "probe", "code": "pass", "test_tool_name": "ping", "test_arguments": {},
}  # fmt: skip


@pytest.mark.parametrize("mode", _MODES)
async def test_build_and_deploy_is_refused_before_building(monkeypatch, outside, mode):
    """要求一併部署的演化工具：先說不能部署，不跳卡、不建環境、不改草稿."""
    _owned_by(monkeypatch, _SHARED)
    args = {**_BUILD, "submit_for_deploy": True}

    result, events = await _run(monkeypatch, _BUILD_TOOL, mode, args)

    _refused(result)
    assert "tool_approval_request" not in events
    assert outside.reached == []
    assert evolution.EvolutionPathGuard.read_tool_file("probe", "server.py") == "print('hi')"


@pytest.mark.parametrize("submit", [True, False])
async def test_the_build_tool_checks_deploying_itself(monkeypatch, outside, submit):
    """只建置與試跑照舊；試過之後說清楚誰能部署."""
    _owned_by(monkeypatch, _SHARED)
    built = AsyncMock(return_value="Development Success")
    monkeypatch.setattr(evolution, "write_mcp_implementation", built)
    tested = AsyncMock(return_value=SimpleNamespace(text="ok", passed=True))
    monkeypatch.setattr(evolution, "_verify_mcp", tested)

    result = await evolution.evolution_implement_and_verify(
        **_BUILD, submit_for_deploy=submit, identity=_SOUL
    )

    if submit:
        _refused(result)
        built.assert_not_awaited()
    else:
        built.assert_awaited_once()
        assert "Only souls whose owners are all admins can deploy" in result
    assert outside.reached == []


@pytest.mark.parametrize("name", _CALLS)
async def test_a_call_without_an_identity_is_refused(outside, name):
    """執行器一定會帶身分；直接呼叫沒帶時也不放行."""
    result = await tool_registry[name](**_CALLS[name], _interactive=True)

    assert json.loads(result)["error_class"] == "permission_denied"
    assert outside.reached == []


@pytest.mark.parametrize("agent_id", sorted(SYSTEM_AGENT_IDS))
def test_system_agents_are_not_told_to_find_an_owner(monkeypatch, agent_id):
    """它們不是靈魂，給了主人也用不了建立工具，不叫人這樣做."""
    _owned_by(monkeypatch, _SHARED)

    _refused(creation.system_tool_refusal(AgentIdentity(agent_id=agent_id)) or "")


@pytest.mark.parametrize("name", _CALLS)
async def test_souls_only_admins_own_work_as_before(monkeypatch, outside, name):
    _owned_by(monkeypatch, [_user("admin", ["Alice"]), _user("admin", ["Alice"], "second")])

    with contextlib.suppress(LookupError):
        await tool_registry[name](**_CALLS[name], identity=_SOUL, _interactive=True)

    assert len(outside.reached) == 1


@pytest.mark.parametrize("name", ["request_mcp_creation", "request_skill_install"])
async def test_an_owner_added_while_the_window_was_open_counts(monkeypatch, outside, name):
    """自帶視窗的兩個工具：按了核准之後再看一次主人."""
    _owned_by(monkeypatch, [_user("admin", ["Alice"])])

    async def approved(**_kw: Any) -> tuple[bool, dict[str, Any]]:
        _owned_by(monkeypatch, _SHARED)
        return True, {}

    for module in (evolution, system):
        monkeypatch.setattr(module, "request_approval", approved)

    result = await tool_registry[name](**_CALLS[name], identity=_SOUL, _interactive=True)

    _refused(result)
    assert json.loads(outside.servers.read_text(encoding="utf-8")) == {"mcpServers": {}}


@pytest.mark.parametrize("name", _CALLS)
async def test_people_without_a_soul(monkeypatch, outside, name):
    """身分是人的時候，執行器本來就不給內建工具；工具自己的檢查只認管理員."""
    _owned_by(monkeypatch, _SHARED)
    general = AgentIdentity(agent_id="normal", is_human=True, human_role="normal")
    admin = AgentIdentity(agent_id="admin", is_human=True, human_role="admin")

    for person in (general, admin):
        result, _events = await _run(monkeypatch, name, "YOLO", identity=person)
        _refused(result, "native_tool_rbac")
    refused = json.loads(await tool_registry[name](**_CALLS[name], identity=general))
    assert refused["error_class"] == "permission_denied"
    with contextlib.suppress(LookupError):
        await tool_registry[name](**_CALLS[name], identity=admin, _interactive=True)
    assert len(outside.reached) == 1


@pytest.mark.parametrize("name", _CALLS)
async def test_unreadable_accounts_are_not_a_yes(monkeypatch, outside, name):
    def unreadable(_self: object) -> list[User]:
        raise ToukaException(ErrorCode.PERSISTENCE_ERROR)

    monkeypatch.setattr(authorization_gateway.AuthService, "get_all_users", unreadable)

    result, _events = await _run(monkeypatch, name, "YOLO")

    _refused(result, "owners_unread")
    assert outside.reached == []


async def test_an_outside_tool_with_the_same_name_is_left_alone(monkeypatch, outside):
    """外部 MCP 也叫 ``create_mcp`` 時不碰全系統的設定，照它自己的規則走."""
    _owned_by(monkeypatch, _SHARED)
    monkeypatch.setattr(permission_service, "evaluate_policy", _POLICY.evaluate)
    executor = ToolExecutor(
        protocol_manager=None, tool_registry={}, memory_tool_registry={}, enforce_advertised=False,
    )  # fmt: skip
    ctx = {"identity": _SOUL, "auth_level": "YOLO", "session_id": "s-system"}

    result = await executor.execute_to_queue("create_mcp", {}, "r", ctx, asyncio.Queue())

    assert "admins_only" not in result


# 會寫進全系統技能或 MCP 設定的呼叫（建立引擎、技能服務、MCP Hub、設定檔），和這幾個工具自己
_WRITES = {
    "create_skill", "create_mcp", "scaffold_and_create_mcp", "scaffold_mcp",
    "update_skill", "delete_skill", "install_skill_from_catalog", "install_skill_from_url",
    "register_server", "install", "save_config_json", "add_server",
    "_save_deployment", "request_mcp_creation", "request_skill_install",
}  # fmt: skip


def _writers(source: str) -> set[str]:
    """原始碼裡有呼叫 ``_WRITES`` 的函式（類別裡的也算）."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
            continue
        calls = (child.func for child in ast.walk(node) if isinstance(child, ast.Call))
        if any(getattr(call, "attr", getattr(call, "id", None)) in _WRITES for call in calls):
            found.add(node.name)
    return found


def test_every_tool_that_writes_the_shared_settings_is_covered():
    """新工具寫進全系統的技能或 MCP 設定時，要加進 ``SYSTEM_TOOLS`` 並自己再查一次.

    照名字認得 ``_WRITES`` 裡的寫法；用全新的寫法寫檔時，要自己加進去。
    """
    writers: set[str] = set()
    for path in (_REPO / "ToukaProxy/src/tools").rglob("*.py"):
        writers |= _writers(path.read_text(encoding="utf-8"))
    covered = creation.SYSTEM_TOOLS | {"evolution_implement_and_verify"}  # 只有要求部署時才擋
    assert writers - {"_save_deployment"} == covered == set(_CALLS) | {_BUILD_TOOL}


@pytest.mark.parametrize(
    "body",
    ["skill_service.update_skill(x)", "register_server(x)", "await request_mcp_creation(x)"],
)
def test_the_scan_sees_other_ways_to_write(body):
    assert _writers(f"class A:\n    async def new_tool(x):\n        {body}\n") == {"new_tool"}
