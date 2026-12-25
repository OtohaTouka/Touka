"""寫進全系統技能與 MCP 設定的工具：主人裡有一般帳號的靈魂不能用（ADR-0377 決定 14）.

五個工具都經真的執行器跑；帳號、建立引擎、審查員與核准視窗是替身，設定檔在暫存資料夾。
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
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
    monkeypatch: pytest.MonkeyPatch, name: str, mode: str, identity: AgentIdentity = _SOUL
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
        task = asyncio.create_task(executor.execute_to_queue(name, _CALLS[name], "r", ctx, queue))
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
    assert body["error_class"] == (
        "permission_denied" if reason == "admins_only" else "internal_error"
    )
    assert body["reason"] == reason


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("owners", _BLOCKED)
@pytest.mark.parametrize("name", _CALLS)
async def test_refused_before_anyone_is_asked(monkeypatch, outside, name, owners, mode):
    _owned_by(monkeypatch, _BLOCKED[owners])

    result, events = await _run(monkeypatch, name, mode)

    _refused(result)
    assert "tool_approval_request" not in events
    assert outside.reached == []
    assert json.loads(outside.servers.read_text(encoding="utf-8")) == {"mcpServers": {}}


@pytest.mark.parametrize("name", _CALLS)
async def test_the_tool_itself_checks_too(monkeypatch, outside, name):
    """演化工具會直接呼叫部署那一步；等核准時主人也可能換過。"""
    _owned_by(monkeypatch, _SHARED)

    result = await tool_registry[name](**_CALLS[name], identity=_SOUL, _interactive=True)

    _refused(result)
    assert outside.reached == []


@pytest.mark.parametrize("name", _CALLS)
async def test_souls_only_admins_own_work_as_before(monkeypatch, outside, name):
    _owned_by(monkeypatch, [_user("admin", ["Alice"]), _user("admin", ["Alice"], "second")])

    with contextlib.suppress(LookupError):
        await tool_registry[name](**_CALLS[name], identity=_SOUL, _interactive=True)

    assert len(outside.reached) == 1


@pytest.mark.parametrize("name", _CALLS)
async def test_people_without_a_soul(monkeypatch, outside, name):
    """直接用一般模型聊天時，身分是那個人自己."""
    _owned_by(monkeypatch, _SHARED)
    general = AgentIdentity(agent_id="normal", is_human=True, human_role="normal")
    admin = AgentIdentity(agent_id="admin", is_human=True, human_role="admin")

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


def test_every_tool_that_writes_the_shared_settings_is_covered():
    """新工具寫進全系統的技能或 MCP 設定時，要加進 ``SYSTEM_TOOLS`` 並自己再查一次."""
    marks = ("creation_api.", "save_config_json(", "_save_deployment(skill_id", "add_server(")
    writers: set[str] = set()
    for path in (_REPO / "ToukaProxy/src/tools").rglob("*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            text = ast.unparse(node)
            if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
                writers |= {node.name for mark in marks if mark in text}
    assert writers - {"_save_deployment"} == creation.SYSTEM_TOOLS == set(_CALLS)
