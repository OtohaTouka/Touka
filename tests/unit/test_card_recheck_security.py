"""核准那一刻重算（C4，ADR-0370）：核准的一定是卡上那條，等待期間情況變了卡就作廢.

等卡期間對話換綁了專案、專案改指別的資料夾（編號不變）、專案讀不到、執行器掉線、降級去處變了、
政策變成拒絕或「只有人能核准」、角色授權被收回、MCP 換成另一台、參數被改，人按了核准也不執行：
結局 ``card_stale``（原因碼 ``approval_card_stale``）。沒有變的照常放行，長等也不受同意帳本
10 分鐘有效期的影響（核准時重記帳本）。不是隔離工具（``write``）的層級只是全域快照，執行器重啟
不讓它的卡作廢。

全部沙盒：卡經真的 ``approval_service``；層級、專案、監看與政策在測試裡指定，不連任何外部服務。
資料夾改指的測試不換掉專案查詢：走 ``tmp_path`` 的真資料庫和產品存專案的那一段。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from src.models.identity import AgentIdentity
from src.models.permissions import PermissionsConfig, RoleConfig
from src.models.policy import PolicyDecision
from src.protocols.manager import ProtocolManager
from src.protocols.mcp.canonical import McpCompleteOutcome
from src.protocols.mcp.sdk_adapter import UNKNOWN_PROTOCOL_VERSION
from src.protocols.registry import ProtocolRegistry, ProtocolServerConfig
from src.routers import ui_sessions
from src.services import approval_flow
from src.services import tool_executor as executor_module
from src.services.approval_service import approval_service
from src.services.auto_reviewer import ReviewOutcome
from src.services.isolation import consent as consent_mod
from src.services.isolation.consent import ConsentKey, consent_ledger, consent_subject
from src.services.isolation.status import FallbackPlan, LevelDecision, isolation_monitor
from src.services.permission_service import permission_service
from src.services.review import evidence
from src.utils.async_db import get_async_db
from src.utils.isolation_policy import TERMINAL_TOOLS, VERIFY_ACTION

from tests.support.hook_wiring import (
    SOUL,
    WAIT_S,
    Recorder,
    cards,
    clean_approval_state,
    executor_with,
    run_tool,
)
from tests.support.session_db import empty_session_db as empty_session_db

pytestmark = pytest.mark.usefixtures("empty_session_db")

_WRITE = {"scope": "personal", "path": "notes/a.md", "content": "hello"}
_COMMAND = {"command": "pytest -q"}
_FEATURES = frozenset({"fs"})


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    consent_ledger.clear()
    yield from clean_approval_state(monkeypatch)
    consent_ledger.clear()


@pytest.fixture
def denied(monkeypatch) -> list[str | None]:
    seen: list[str | None] = []
    monkeypatch.setattr(
        executor_module, "notify_permission_denied", lambda _ctx, _call, reason: seen.append(reason)
    )
    return seen


@pytest.fixture
def outcomes(monkeypatch) -> list[str]:
    seen: list[str] = []
    monkeypatch.setattr(
        approval_flow.approval_stats, "record_card", lambda _tag, _name, ended: seen.append(ended)
    )
    return seen


class _Levels:
    """政策時與核准時依序回這些層級；終端類工具照真的那樣記帳本（其他工具不記）。"""

    def __init__(self, *levels: LevelDecision) -> None:
        self.levels = list(levels)
        self.calls = 0

    async def __call__(self, identity, ctx, session_id, call_id, *, tool, args, builtin=True):
        del ctx, builtin
        level = self.levels[min(self.calls, len(self.levels) - 1)]
        self.calls += 1
        if tool in TERMINAL_TOOLS or tool == VERIFY_ACTION:
            consent_ledger.record_policy(
                ConsentKey.of(identity, session_id, call_id),
                level=level.level,
                subject=consent_subject(tool, args),
                reason=level.reason,
            )
        return level


class _Monitor:
    """降級去處依序回這些（其他照真的 monitor）。"""

    def __init__(self, *kinds: str) -> None:
        self.kinds = list(kinds)

    def snapshot(self):
        return isolation_monitor.snapshot()

    def local_decision(self):
        return isolation_monitor.local_decision()

    def fallback_for(self, *, profile_complete: bool, executor_eligible: bool = False):
        del profile_complete, executor_eligible
        kind = self.kinds.pop(0) if len(self.kinds) > 1 else self.kinds[0]
        return FallbackPlan(kind, _FEATURES)


class _Projects:
    """對話綁的專案：``value`` 是現在的專案；``broken`` 時讀不到。"""

    def __init__(self, value: str | None) -> None:
        self.value = value
        self.broken = False

    async def __call__(self, _ctx, _session_id):
        if self.broken:
            raise OSError
        return self.value


def _use(monkeypatch, *levels: LevelDecision, fallbacks: tuple[str, ...] = ("landlock",)) -> None:
    monkeypatch.setattr(executor_module, "policy_level", _Levels(*levels))
    monkeypatch.setattr(approval_flow, "isolation_monitor", _Monitor(*fallbacks))


def _projects(monkeypatch, value: str | None = "proj-1") -> _Projects:
    projects = _Projects(value)
    monkeypatch.setattr(approval_flow, "session_project_id_strict", projects)
    return projects


async def _approve_after(task: asyncio.Task, change=None, *, payload: dict | None = None):
    async with asyncio.timeout(WAIT_S):
        while not approval_service._pending:
            assert not task.done(), "應該跳出審批卡"
            await asyncio.sleep(0.005)
    exec_id = next(iter(approval_service._pending))
    if change is not None:
        changed = change()
        if changed is not None:
            await changed
    await approval_service.resolve(
        exec_id, approved=True, resolver="tester", response_payload=payload
    )
    return await asyncio.wait_for(task, WAIT_S)


def _start(executor, tool: str, args: dict[str, Any]) -> asyncio.Task:
    return asyncio.create_task(run_tool(executor, tool, args, mode="Manual"))


def _stale(result: str, recorder: Recorder) -> None:
    assert json.loads(result)["reason"] == "approval_card_stale"
    assert recorder.calls == []


def _decisions(events: list[dict[str, Any]]) -> list[str]:
    return [e["decision"] for e in events if e.get("type") == "tool_approval_resolved"]


async def test_a_card_approved_after_the_project_was_rebound_is_void(monkeypatch, denied, outcomes):
    projects = _projects(monkeypatch)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})

    def _rebind():
        projects.value = "proj-2"

    result, events = await _approve_after(_start(executor, "write", dict(_WRITE)), _rebind)
    _stale(result, recorder)
    assert _decisions(events) == [approval_flow.CARD_STALE]
    assert outcomes == ["card_stale"]
    assert denied == ["approval_card_stale"]


_PROJECT = "proj-real"
_HUMAN = AgentIdentity.for_role(agent_id="human-owner", role="admin", is_human=True)


async def _save_project(root: str) -> None:
    """產品存專案的那一段（``/projects/save`` 過了權限與驗證之後）。"""
    project = ui_sessions.ProjectModel(id=_PROJECT, name="game", root_path=root)
    await ui_sessions._write_project(project, _HUMAN)


async def _bind_session() -> None:
    async with get_async_db() as db:
        await db.execute(
            "INSERT OR REPLACE INTO user_sessions (id, agent_id, project_id) VALUES (?, ?, ?)",
            ("s-hook", SOUL.agent_id, _PROJECT),
        )
        await db.commit()


async def _repoint() -> None:
    await _save_project("/projects/b")


async def _recreate() -> None:
    """刪掉專案、用同一個編號和同一個資料夾重建，對話再綁回去。"""
    async with get_async_db() as db:
        await db.execute("DELETE FROM projects WHERE id = ?", (_PROJECT,))
        await db.commit()
    await _save_project("/projects/a")


async def _delete() -> None:
    async with get_async_db() as db:
        await db.execute("DELETE FROM projects WHERE id = ?", (_PROJECT,))
        await db.commit()


async def _rename() -> None:
    project = ui_sessions.ProjectModel(id=_PROJECT, name="new name", root_path="/projects/a")
    await ui_sessions._write_project(project, _HUMAN)


_PROJECT_CALLS = {
    "terminal": ("execute_command", {"command": "rm -rf build"}),
    "git_write": ("git_write", {"action": "new_branch", "branch": "fix/a"}),
    "write": ("write", {"scope": "project", "path": "a.md", "content": "hello"}),
}


@pytest.mark.parametrize("change", [_repoint, _recreate, _delete])
@pytest.mark.parametrize("case", list(_PROJECT_CALLS))
async def test_a_project_moved_to_another_folder_voids_the_card(monkeypatch, case, change):
    """編號不變、資料夾換了（或刪掉重建）：核准會在新的資料夾執行，所以作廢。真的沙盒資料庫。"""
    _use(monkeypatch, LevelDecision("executor"))
    await _save_project("/projects/a")
    await _bind_session()
    tool, args = _PROJECT_CALLS[case]
    recorder = Recorder()
    executor = executor_with(monkeypatch, {tool: recorder})
    result, events = await _approve_after(_start(executor, tool, dict(args)), change)
    _stale(result, recorder)
    assert _decisions(events) == [approval_flow.CARD_STALE]


@pytest.mark.parametrize("case", list(_PROJECT_CALLS))
async def test_renaming_the_project_keeps_the_card(monkeypatch, case):
    _use(monkeypatch, LevelDecision("executor"))
    await _save_project("/projects/a")
    await _bind_session()
    tool, args = _PROJECT_CALLS[case]
    recorder = Recorder()
    executor = executor_with(monkeypatch, {tool: recorder})
    result, events = await _approve_after(_start(executor, tool, dict(args)), _rename)
    assert _decisions(events) == ["approved"], result
    assert len(recorder.calls) == 1


async def test_a_verification_command_card_sees_the_folder_change(monkeypatch):
    monkeypatch.setattr(approval_flow, "policy_level", _Levels(LevelDecision("executor")))
    await _save_project("/projects/a")
    async with get_async_db() as db:
        await db.execute(
            "INSERT INTO user_sessions (id, agent_id, project_id) VALUES (?, ?, ?)",
            ("s-verify", SOUL.agent_id, _PROJECT),
        )
        await db.commit()
    emitted: list[dict[str, Any]] = []
    task = asyncio.create_task(_approver(emitted)("pytest -q"))
    assert await _approve_after(task, _repoint) == approval_flow.CARD_STALE


async def test_an_unreadable_project_at_approval_voids_the_card(monkeypatch):
    projects = _projects(monkeypatch)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})

    def _break():
        projects.broken = True

    result, _events = await _approve_after(_start(executor, "write", dict(_WRITE)), _break)
    _stale(result, recorder)


async def test_a_project_that_was_never_readable_voids_the_card(monkeypatch):
    """跳卡時就讀不到、核准時也讀不到：不知道有沒有換，不算「一樣」。"""
    projects = _projects(monkeypatch)
    projects.broken = True
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    result, _events = await _approve_after(_start(executor, "write", dict(_WRITE)))
    _stale(result, recorder)


async def test_a_card_approved_after_the_executor_went_down_is_void(monkeypatch):
    _projects(monkeypatch)
    _use(monkeypatch, LevelDecision("executor"), LevelDecision("none", "executor_unreachable"))
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    result, events = await _approve_after(_start(executor, "execute_command", dict(_COMMAND)))
    (card,) = cards(events)
    assert card["isolation"]["level"] == "executor"
    _stale(result, recorder)


async def test_a_none_card_whose_fallback_changed_is_void(monkeypatch):
    _projects(monkeypatch)
    none = LevelDecision("none", "executor_unreachable")
    _use(monkeypatch, none, none, fallbacks=("executor", "direct"))
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    task = _start(executor, "execute_command", dict(_COMMAND))
    result, events = await _approve_after(task, payload={"isolation_ack": "executor"})
    (card,) = cards(events)
    assert card["isolation"]["fallback"] == "executor"
    _stale(result, recorder)


async def test_a_write_card_survives_an_executor_restart(monkeypatch):
    """``write`` 不記帳本：層級只是全域快照，變了也照常放行（只比對卡上有隔離標示的）。"""
    _projects(monkeypatch)
    _use(monkeypatch, LevelDecision("executor"), LevelDecision("none", "executor_unreachable"))
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    result, events = await _approve_after(_start(executor, "write", dict(_WRITE)))
    assert _decisions(events) == ["approved"]
    assert len(recorder.calls) == 1, result


def _policy_turns(
    monkeypatch, later: PolicyDecision, *, first: PolicyDecision | None = None
) -> list[PolicyDecision]:
    """政策第一次照範例檔判（或 ``first``），之後回 ``later``（例如等卡期間黑名單重新載入）。"""
    evaluate = permission_service.evaluate_policy
    seen: list[PolicyDecision] = []

    def _evaluate(context):
        decision = later if seen else first or evaluate(context)
        seen.append(decision)
        return decision

    monkeypatch.setattr(permission_service, "evaluate_policy", _evaluate)
    return seen


async def test_a_policy_that_turned_deny_voids_the_card(monkeypatch):
    _projects(monkeypatch)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    seen = _policy_turns(monkeypatch, PolicyDecision(effect="DENY", reason="blacklist"))
    result, _events = await _approve_after(_start(executor, "execute_command", dict(_COMMAND)))
    _stale(result, recorder)
    assert [d.effect for d in seen] == ["CONFIRM", "DENY"]


async def test_the_policy_is_judged_again_with_the_new_isolation(monkeypatch):
    """重跑政策用現在的隔離，其他欄位照跳卡前那一份（本機呼叫核對過的資料不能被蓋掉）。"""
    _projects(monkeypatch)
    refused = LevelDecision("none", "not_in_project_space", refused=True)
    _use(monkeypatch, LevelDecision("executor"), refused)
    executor = executor_with(monkeypatch, {"write": Recorder()})
    contexts: list[dict[str, Any]] = []
    evaluate = permission_service.evaluate_policy

    def _evaluate(context):
        contexts.append(dict(context.environment))
        return evaluate(context)

    monkeypatch.setattr(permission_service, "evaluate_policy", _evaluate)
    await _approve_after(_start(executor, "write", dict(_WRITE)))
    first, second = contexts
    assert (first["isolation"], first["isolation_refused"]) == ("executor", None)
    assert (second["isolation"], second["isolation_refused"]) == ("none", refused.refused_reason)
    changing = {"isolation", "isolation_refused"}
    assert {k: v for k, v in first.items() if k not in changing} == {
        k: v for k, v in second.items() if k not in changing
    }


async def test_a_new_human_only_floor_voids_an_unmarked_card(monkeypatch):
    _projects(monkeypatch)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    _policy_turns(monkeypatch, PolicyDecision(effect="HUMAN_ONLY", reason="floor"))
    result, _events = await _approve_after(_start(executor, "write", dict(_WRITE)))
    _stale(result, recorder)


class _Roles:
    """權限表：``set`` 換掉整份（管理員在等卡期間存檔）；查授權走真的 ``resolve_grants``。"""

    def __init__(self, monkeypatch) -> None:
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(permission_service, "_auto_reload_check", lambda: None)
        self.set(RoleConfig(allowed_tools=["*"], allowed_mcp_servers=["*"]))

    def set(self, owner: RoleConfig, **floor: list[str]) -> None:
        config = PermissionsConfig(roles={"Owner": owner}, **floor)
        self.monkeypatch.setattr(permission_service, "roles_config", config)


_FULL_ROLE = {"allowed_tools": ["*"], "allowed_mcp_servers": ["*"]}
_REVOKED = {
    "role-list": ({"allowed_tools": ["read"]}, {}),
    "role-denied": ({**_FULL_ROLE, "denied_tools": ["write"]}, {}),
    "global-denied": (_FULL_ROLE, {"global_denied_tools": ["write"]}),
}


@pytest.mark.parametrize("registry", ["builtin", "memory"])
@pytest.mark.parametrize("case", list(_REVOKED))
async def test_a_native_tool_taken_from_the_role_voids_the_card(
    monkeypatch, denied, case, registry
):
    """等卡期間權限表收回這個工具：核准不能繞過同一輪再呼叫一次會碰到的那一關。"""
    _projects(monkeypatch)
    roles = _Roles(monkeypatch)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    if registry == "memory":
        executor.memory_tool_registry, executor.tool_registry = executor.tool_registry, {}
    owner, floor = _REVOKED[case]
    result, events = await _approve_after(
        _start(executor, "write", dict(_WRITE)), lambda: roles.set(RoleConfig(**owner), **floor)
    )
    _stale(result, recorder)
    assert _decisions(events) == [approval_flow.CARD_STALE]
    assert denied == ["approval_card_stale"]
    again, _events = await run_tool(executor, "write", dict(_WRITE), mode="Manual")
    assert json.loads(again)["reason"] == "native_tool_rbac"


async def test_taking_away_another_tool_keeps_the_card(monkeypatch):
    _projects(monkeypatch)
    roles = _Roles(monkeypatch)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    result, events = await _approve_after(
        _start(executor, "write", dict(_WRITE)),
        lambda: roles.set(RoleConfig(**_FULL_ROLE), global_denied_tools=["delete"]),
    )
    assert _decisions(events) == ["approved"], result
    assert len(recorder.calls) == 1


def _mcp(monkeypatch, tmp_path) -> tuple[Any, ProtocolManager, list[tuple[str, str]]]:
    """真的 ``ProtocolManager``（設定在 ``tmp_path``），送出那一步換成記錄，不連任何伺服器。"""
    path = tmp_path / "server_config.json"
    server = {"url": "https://notes.example/mcp"}
    path.write_text(json.dumps({"mcpServers": {"notes": server}}), encoding="utf-8")
    manager = ProtocolManager(ProtocolRegistry(str(path)))
    sent: list[tuple[str, str]] = []

    async def _send(server_id, tool, _args, **_kwargs):
        sent.append((server_id, tool))
        return McpCompleteOutcome(
            source_protocol_version=UNKNOWN_PROTOCOL_VERSION,
            content=[{"type": "text", "text": "sent"}],
        )

    monkeypatch.setattr(manager, "call_tool_on_server", _send)
    executor = executor_with(monkeypatch, {})
    executor.protocol_manager = manager
    return executor, manager, sent


_MCP_REVOKED = {
    "server": ({"allowed_tools": ["*"]}, {}),
    "tool": ({**_FULL_ROLE, "denied_mcp_tools": ["notes/send_mail"]}, {}),
    "global": (_FULL_ROLE, {"global_denied_mcp_tools": ["notes/send_mail"]}),
}


@pytest.mark.parametrize("case", list(_MCP_REVOKED))
async def test_an_mcp_tool_taken_from_the_role_voids_the_card(monkeypatch, tmp_path, case):
    _projects(monkeypatch)
    roles = _Roles(monkeypatch)
    executor, _manager, sent = _mcp(monkeypatch, tmp_path)
    owner, floor = _MCP_REVOKED[case]
    result, events = await _approve_after(
        _start(executor, "notes__send_mail", {"to": "a"}),
        lambda: roles.set(RoleConfig(**owner), **floor),
    )
    assert json.loads(result)["reason"] == "approval_card_stale"
    assert _decisions(events) == [approval_flow.CARD_STALE]
    assert sent == []


@pytest.mark.parametrize(
    ("url", "expected", "calls"),
    [
        ("https://other.example/mcp", approval_flow.CARD_STALE, []),
        (None, approval_flow.CARD_STALE, []),
        ("https://notes.example/mcp", "approved", [("notes", "send_mail")]),
    ],
    ids=["another-address", "removed", "reconnected"],
)
async def test_an_mcp_server_swapped_under_the_same_name_voids_the_card(
    monkeypatch, tmp_path, url, expected, calls
):
    """參數只能送到卡片跳出時的那一台；只是重新載入同一份設定不作廢。"""
    _projects(monkeypatch)
    _Roles(monkeypatch)
    executor, manager, sent = _mcp(monkeypatch, tmp_path)

    def _swap():
        servers = {} if url is None else {"notes": ProtocolServerConfig(url=url)}
        monkeypatch.setattr(manager.registry, "servers", servers)

    task = _start(executor, "notes__send_mail", {"to": "a"})
    result, events = await _approve_after(task, _swap)
    assert _decisions(events) == [expected], result
    assert sent == calls


async def test_a_project_moved_while_the_reviewer_thinks_voids_the_card(monkeypatch):
    """審查理由講的是送審那一刻的專案：審查期間改指，之後的卡核准也不算數。"""
    projects = _projects(monkeypatch)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    _policy_turns(
        monkeypatch, PolicyDecision(effect="CONFIRM"), first=PolicyDecision(effect="REVIEW")
    )

    async def _review(_call, _interactive):
        projects.value = "proj-2"
        return ReviewOutcome("escalate", "ask the human", code="test")

    monkeypatch.setattr(executor, "_run_auto_review", _review)
    result, events = await _approve_after(_start(executor, "write", dict(_WRITE)))
    (card,) = cards(events)
    assert "ask the human" in card["review_reason"]
    _stale(result, recorder)


async def test_changed_arguments_void_the_card(monkeypatch):
    _projects(monkeypatch)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"write": recorder})
    args = dict(_WRITE)

    def _swap():
        args["content"] = "something else"

    result, _events = await _approve_after(_start(executor, "write", args), _swap)
    _stale(result, recorder)


async def test_a_none_card_approved_after_the_consent_ttl_still_counts(monkeypatch):
    """長等過了帳本的有效期：核准時重記帳本，照卡上的那樣記同意，執行時取得到。"""
    monkeypatch.setattr(consent_mod, "CONSENT_TTL_SECONDS", 0.2)
    _projects(monkeypatch)
    none = LevelDecision("none", "executor_unreachable")
    _use(monkeypatch, none, fallbacks=("landlock",))
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    task = _start(executor, "execute_command", dict(_COMMAND))

    async def _late() -> None:
        await asyncio.sleep(0.35)

    async with asyncio.timeout(WAIT_S):
        while not approval_service._pending:
            await asyncio.sleep(0.005)
    await _late()
    exec_id = next(iter(approval_service._pending))
    await approval_service.resolve(
        exec_id, approved=True, resolver="tester", response_payload={"isolation_ack": "landlock"}
    )
    _result, events = await asyncio.wait_for(task, WAIT_S)
    assert _decisions(events) == ["approved"]
    assert len(recorder.calls) == 1
    (card,) = cards(events)
    key = ConsentKey.of(SOUL, "s-hook", card["call_id"])
    grant = consent_ledger.take(key, subject=consent_subject("execute_command", _COMMAND))
    assert grant is not None and grant.consent is not None
    assert grant.consent.fallback == "landlock"


async def test_an_unchanged_card_runs_exactly_what_it_showed(monkeypatch):
    _projects(monkeypatch)
    recorder = Recorder()
    executor = executor_with(monkeypatch, {"execute_command": recorder})
    result, events = await _approve_after(_start(executor, "execute_command", dict(_COMMAND)))
    assert _decisions(events) == ["approved"], result
    (card,) = cards(events)
    (call,) = recorder.calls
    assert call["command"] == card["args"]["command"] == _COMMAND["command"]


def _approver(emitted: list[dict[str, Any]]) -> approval_flow.CommandApprover:
    async def _emit(event):
        emitted.append(event)

    return approval_flow.CommandApprover(
        emit=_emit,
        parent_call_id="rr-1",
        agent_id=SOUL.agent_id,
        session_id="s-verify",
        identity=SOUL,
        ctx={"session_id": "s-verify"},
    )


async def test_a_verification_command_card_rechecks_its_level(monkeypatch):
    levels = _Levels(LevelDecision("executor"), LevelDecision("none", "executor_unreachable"))
    monkeypatch.setattr(approval_flow, "policy_level", levels)
    monkeypatch.setattr(approval_flow, "session_project_id_strict", _Projects("proj-1"))
    emitted: list[dict[str, Any]] = []
    task = asyncio.create_task(_approver(emitted)("pytest -q"))
    assert await _approve_after(task) == approval_flow.CARD_STALE
    assert levels.calls == 2


async def test_a_verification_command_card_whose_space_now_refuses_is_void(monkeypatch):
    """層級一樣是 none、去處一樣，只差專用空間改成拒絕：只有比對 ``refused_reason`` 看得到。"""
    none = LevelDecision("none", "not_in_project_space")
    refused = LevelDecision("none", "not_in_project_space", refused=True)
    monkeypatch.setattr(approval_flow, "policy_level", _Levels(none, refused))
    monkeypatch.setattr(approval_flow, "isolation_monitor", _Monitor("landlock"))
    monkeypatch.setattr(approval_flow, "session_project_id_strict", _Projects("proj-1"))
    emitted: list[dict[str, Any]] = []
    task = asyncio.create_task(_approver(emitted)("pytest -q"))
    verdict = await _approve_after(task, payload={"isolation_ack": "landlock"})
    assert verdict == approval_flow.CARD_STALE


async def test_a_verification_command_card_rechecks_its_project(monkeypatch):
    monkeypatch.setattr(approval_flow, "policy_level", _Levels(LevelDecision("executor")))
    projects = _Projects("proj-1")
    monkeypatch.setattr(approval_flow, "session_project_id_strict", projects)
    emitted: list[dict[str, Any]] = []
    task = asyncio.create_task(_approver(emitted)("pytest -q"))

    def _rebind():
        projects.value = "proj-2"

    assert await _approve_after(task, _rebind) == approval_flow.CARD_STALE
    (result,) = [e for e in emitted if e.get("type") == "tool_result"]
    assert json.loads(result["result"])["reason"] == "approval_card_stale"


async def test_a_verification_command_card_rechecks_the_role(monkeypatch):
    """互審是 ``mission_tools`` 的動作：等卡期間角色拿掉它，驗證指令的核准也不算數。"""
    monkeypatch.setattr(approval_flow, "policy_level", _Levels(LevelDecision("executor")))
    monkeypatch.setattr(approval_flow, "session_project_id_strict", _Projects("proj-1"))
    roles = _Roles(monkeypatch)
    emitted: list[dict[str, Any]] = []
    task = asyncio.create_task(_approver(emitted)("pytest -q"))

    def _revoke():
        roles.set(RoleConfig(allowed_tools=["*"], denied_tools=["mission_tools"]))

    assert await _approve_after(task, _revoke) == approval_flow.CARD_STALE


async def test_a_verification_command_whose_project_was_never_readable_is_void(monkeypatch):
    monkeypatch.setattr(approval_flow, "policy_level", _Levels(LevelDecision("executor")))
    projects = _Projects("proj-1")
    projects.broken = True
    monkeypatch.setattr(approval_flow, "session_project_id_strict", projects)
    emitted: list[dict[str, Any]] = []
    task = asyncio.create_task(_approver(emitted)("pytest -q"))
    assert await _approve_after(task) == approval_flow.CARD_STALE


async def test_an_unchanged_verification_command_card_is_approved(monkeypatch):
    monkeypatch.setattr(approval_flow, "policy_level", _Levels(LevelDecision("executor")))
    monkeypatch.setattr(approval_flow, "session_project_id_strict", _Projects("proj-1"))
    emitted: list[dict[str, Any]] = []
    approver = _approver(emitted)
    task = asyncio.create_task(approver("pytest -q"))
    assert await _approve_after(task) == "approved"
    assert approver.take_consent("pytest -q") is not None


@pytest.mark.parametrize(
    ("strategies", "level", "expected"),
    [
        (["CONFIRM", "DENY"], "executor", "denied by command policy (DENY)"),
        (["CONFIRM", None], "executor", "denied by command policy (unknown)"),
        (["CONFIRM", "HUMAN_ONLY"], "executor", evidence.CARD_STALE_COMMAND),
        (["CONFIRM", "CONFIRM"], "refused", evidence.NO_ISOLATED_ENVIRONMENT),
        (["CONFIRM", "CONFIRM"], "executor", None),
        (["CONFIRM", "ALLOW"], "executor", None),
        (["HUMAN_ONLY", "HUMAN_ONLY"], "executor", None),
    ],
    ids=["deny", "unknown", "new-floor", "refused", "same", "looser", "floor-card"],
)
async def test_a_verification_command_is_judged_again_after_approval(
    monkeypatch, strategies, level, expected
):
    """黑名單會熱重載：人核准之後、執行之前再看一次政策（C4）。"""
    seen = iter(strategies)
    monkeypatch.setattr(permission_service, "classify_command", lambda *_a, **_k: next(seen))
    refused = LevelDecision("none", "check_failed", refused=True)
    decisions = iter(
        [LevelDecision("executor"), refused if level == "refused" else LevelDecision("executor")]
    )

    async def _decision(*_args, **_kwargs):
        return next(decisions)

    monkeypatch.setattr(evidence, "command_decision", _decision)

    async def _approved(_cmd: str, **_card: object) -> str:
        return "approved"

    gate = evidence.policy_command_gate(
        SOUL, auth_level="Manual", approver=_approved, still_attended=lambda: True
    )
    assert await gate("pytest -q") == expected


def test_the_stale_wording_asks_for_a_new_card():
    text = approval_flow.approval_denied_error("write", approval_flow.CARD_STALE)
    payload = json.loads(text)
    assert payload["reason"] == "approval_card_stale"
    assert "nothing ran" in payload["message"]
    assert "new card" in payload["suggestion"] and "Do not retry" not in payload["suggestion"]
