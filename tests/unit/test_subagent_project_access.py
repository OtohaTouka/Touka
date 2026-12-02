"""子代理看得到對話綁定的專案；靈魂可以限制成只能看（ADR-0309）。

整條路都是真的：資料庫裡的對話與專案、子代理的組裝與執行、工具清單、權限判定、
檔案工具。只有模型的回應是假的，所以組裝和執行兩個 ctx 只寫了其中一個也抓得到。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from src.config import get_app_data_dir
from src.middleware.layers.context import ContextLayer
from src.middleware.layers.tool import ToolLayer
from src.middleware.pipeline import ProxyPipeline
from src.models.advertised_tools import AdvertisedTools
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.safety import PolicyContext
from src.services.permission_service import permission_service
from src.services.resource_manager import resource_manager
from src.tools import subagent_tools
from src.tools.builtin import tool_registry
from src.tools.builtin.schemas import (
    DISPATCH_SUBAGENT_GROUP_SCHEMA,
    DISPATCH_SUBAGENT_SCHEMA,
    NO_PROJECT_DISPATCH_RULE,
    NO_PROJECT_GROUP_RULE,
)
from src.utils import async_db, task_utils
from src.utils.touka_dirs import LINKED_ROOT, PROTECTED_LOCATION

from tests.helpers.claude_stream import delegate_stream_to_create
from tests.support.session_scope import A, seed
from tests.support.session_scope import scope_db as scope_db

MODEL = "claude-3-5-sonnet"
TEXT_IN_A = "only-in-project-a"
OTHER = "only-in-project-b"
SUB = AgentIdentity.for_role("__subagent_probe__", "Subagent")
READS = ("read", "list", "find", "grep")
CHANGES = ("write", "edit", "insert", "undo", "delete", "ide_open_diff")


def _reply(*calls: tuple[str, dict], text: str | None = None) -> MagicMock:
    """一個假的模型回應：要呼叫的工具，或最後的文字。"""
    blocks: list[MagicMock] = []
    dumped: list[dict[str, Any]] = []
    for index, (name, args) in enumerate(calls):
        block = MagicMock()
        block.type = "tool_use"
        block.id = f"call-{name}-{index}"
        block.name = name
        block.input = args
        blocks.append(block)
        dumped.append({"type": "tool_use", "id": block.id, "name": name, "input": args})
    if text is not None:
        block = MagicMock()
        block.type = "text"
        block.text = text
        blocks.append(block)
        dumped.append({"type": "text", "text": text})
    reply = MagicMock()
    reply.content = blocks
    reply.stop_reason = "tool_use" if calls else "end_turn"
    reply.usage = MagicMock()
    reply.usage.model_dump.return_value = {"input_tokens": 1, "output_tokens": 1}
    reply.model_dump.return_value = {
        "id": "m",
        "model": MODEL,
        "role": "assistant",
        "content": dumped,
        "stop_reason": reply.stop_reason,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    return reply


def _client(*replies: Any) -> MagicMock:
    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=[*replies, _reply(text="完成")])
    return client


def _advertised(client: MagicMock) -> set[str]:
    return {tool["name"] for tool in client.messages.create.call_args_list[0].kwargs["tools"]}


def _results(client: MagicMock) -> str:
    """模型這一路收到的所有工具結果。"""
    found: list[Any] = []
    for message in client.messages.create.call_args_list[-1].kwargs["messages"]:
        content = message.get("content")
        if isinstance(content, list):
            found += [block for block in content if block.get("type") == "tool_result"]
    return json.dumps(found, ensure_ascii=False)


def _parent(client: MagicMock, session_id: str | None, mode: str, **extra: Any) -> PipelineContext:
    return PipelineContext(
        anthropic_client=delegate_stream_to_create(client),
        protocol_manager=MagicMock(get_all_tools=AsyncMock(return_value=[])),
        tool_registry=tool_registry,
        memory_tool_registry={},
        plugin_registry={},
        request_id="parent",
        t0=0.0,
        agent_id=A.agent_id,
        identity=A,
        session_id=session_id,
        auth_level=mode,
        **extra,
    )


async def _run(
    client: MagicMock,
    session_id: str | None,
    mode: str = "Manual",
    *,
    read_only: bool = False,
    **extra: Any,
) -> PipelineContext:
    parent = _parent(client, session_id, mode, **extra)
    await subagent_tools._run_subagent(
        goal="照指示做",
        parent_identity=A,
        parent_request_id="parent",
        base_ctx=parent,
        model=MODEL,
        read_only=read_only,
    )
    return parent


async def _add_project(project_id: str, root: Path) -> None:
    async with async_db.get_async_db() as db:
        await db.execute(
            "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
            "VALUES (?, ?, ?, ?, ?)",
            (project_id, project_id, str(root), "scope-human", 1000),
        )
        await db.commit()


@pytest.fixture
def world(scope_db, tmp_path, monkeypatch):
    """工作區在 app 資料根之外（裡面的位置 Touka 會保護），組裝走真的工具層。"""
    workspace = (tmp_path / "workspace").resolve()
    workspace.mkdir()
    monkeypatch.setattr(resource_manager, "_workspace_root_cached", workspace)
    monkeypatch.setattr(
        "src.services.proxy_service.pipeline", ProxyPipeline([ContextLayer(), ToolLayer()])
    )
    return workspace


async def _bound(workspace: Path, name: str = "a", text: str = TEXT_IN_A) -> tuple[str, Path]:
    """建一個專案和綁定它的對話；回傳對話編號與專案資料夾。"""
    root = workspace / name
    root.mkdir()
    (root / "note.txt").write_text(text, encoding="utf-8")
    await _add_project(f"proj-{name}", root)
    session_id = f"chat-{name}"
    await seed(session_id, project_id=f"proj-{name}")
    return session_id, root


READ_NOTE = ("read", {"scope": "project", "path": "note.txt"})


# ── 看得到哪個專案 ───────────────────────────────────────────────


async def test_a_subagent_reads_the_project_bound_to_the_conversation(world):
    session_id, _ = await _bound(world)
    client = _client(_reply(READ_NOTE))
    await _run(client, session_id)
    assert TEXT_IN_A in _results(client)


async def test_without_a_bound_project_it_cannot_read_even_if_the_model_names_one(world):
    await _bound(world)
    await seed("chat-free")
    client = _client(
        _reply(("read", {"scope": "project", "path": "note.txt", "project_id": "proj-a"}))
    )
    await _run(client, "chat-free")
    results = _results(client)
    assert "No project selected" in results
    assert TEXT_IN_A not in results


async def test_the_model_cannot_switch_to_another_project(world):
    session_id, _ = await _bound(world)
    await _bound(world, "b", OTHER)
    client = _client(
        _reply(("read", {"scope": "project", "path": "note.txt", "project_id": "proj-b"}))
    )
    await _run(client, session_id)
    results = _results(client)
    assert TEXT_IN_A in results
    assert OTHER not in results


async def test_rebinding_during_the_run_does_not_move_the_subagent(world):
    session_id, _ = await _bound(world)
    other_root = world / "b"
    other_root.mkdir()
    (other_root / "note.txt").write_text(OTHER, encoding="utf-8")
    await _add_project("proj-b", other_root)
    client = MagicMock()
    replies = iter([_reply(READ_NOTE), _reply(text="完成")])

    async def create(**_kwargs: Any) -> MagicMock:
        await seed(session_id, project_id="proj-b")
        return next(replies)

    client.messages.create = AsyncMock(side_effect=create)
    await _run(client, session_id)
    assert TEXT_IN_A in _results(client)
    assert OTHER not in _results(client)


async def test_a_project_outside_the_workspace_is_refused(world, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "note.txt").write_text(TEXT_IN_A, encoding="utf-8")
    await _add_project("proj-out", outside)
    await seed("chat-out", project_id="proj-out")
    client = _client(_reply(READ_NOTE))
    await _run(client, "chat-out")
    results = _results(client)
    assert "Project root for 'proj-out' not found" in results
    assert TEXT_IN_A not in results


async def test_a_project_inside_a_protected_location_is_refused(world, monkeypatch):
    app_root = Path(get_app_data_dir()).resolve()
    monkeypatch.setattr(resource_manager, "_workspace_root_cached", app_root)
    root = app_root / "protected-project"
    root.mkdir(exist_ok=True)
    (root / "note.txt").write_text(TEXT_IN_A, encoding="utf-8")
    await _add_project("proj-p", root)
    await seed("chat-p", project_id="proj-p")
    client = _client(_reply(READ_NOTE))
    await _run(client, "chat-p")
    results = _results(client)
    assert PROTECTED_LOCATION in results
    assert TEXT_IN_A not in results


async def test_a_project_reached_through_a_link_is_refused(world):
    real = world / "real"
    real.mkdir()
    (real / "note.txt").write_text(TEXT_IN_A, encoding="utf-8")
    link = world / "linked"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:
        pytest.skip("this system cannot create symbolic links")
    await _add_project("proj-l", link)
    await seed("chat-l", project_id="proj-l")
    client = _client(_reply(READ_NOTE))
    await _run(client, "chat-l")
    results = _results(client)
    assert LINKED_ROOT in results
    assert TEXT_IN_A not in results


async def test_the_parent_context_is_left_alone(world):
    session_id, _ = await _bound(world)
    client = _client(_reply(READ_NOTE))
    parent = await _run(client, session_id, read_only=True)
    assert parent.get("project_id") is None
    assert parent.get("subagent_read_only") is None
    assert parent.get("subagent_run") is None
    assert parent.session_id == session_id


async def test_a_subagent_dispatched_by_a_heartbeat_gets_the_project_too(world):
    session_id, _ = await _bound(world)
    client = _client(_reply(READ_NOTE))
    await _run(client, session_id, "YOLO", heartbeat_run=True, enable_autonomy=True)
    assert TEXT_IN_A in _results(client)


# ── 模式 ─────────────────────────────────────────────────────────


WRITE_NEW = ("write", {"scope": "project", "path": "new.txt", "content": "written"})
DELETE_NOTE = ("delete", {"scope": "project", "path": "note.txt"})


@pytest.mark.parametrize(("mode", "allowed"), [("Manual", False), ("Auto", True), ("YOLO", True)])
async def test_writing_follows_the_conversation_mode(world, mode, allowed):
    session_id, root = await _bound(world)
    await _run(_client(_reply(WRITE_NEW)), session_id, mode)
    assert (root / "new.txt").exists() is allowed


@pytest.mark.parametrize(("mode", "allowed"), [("Manual", False), ("Auto", False), ("YOLO", True)])
async def test_deleting_needs_yolo_because_nobody_is_there_to_approve(world, mode, allowed):
    session_id, root = await _bound(world)
    await _run(_client(_reply(DELETE_NOTE)), session_id, mode)
    assert (root / "note.txt").exists() is not allowed


# ── 只能看 ───────────────────────────────────────────────────────


async def test_a_read_only_subagent_only_sees_tools_that_read(world):
    session_id, _ = await _bound(world)
    client = _client()
    await _run(client, session_id, "YOLO", read_only=True)
    advertised = _advertised(client)
    assert set(READS) <= advertised
    assert not set(CHANGES) & advertised


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
async def test_a_read_only_subagent_cannot_change_files_in_any_mode(world, mode):
    session_id, root = await _bound(world)
    legacy_write = (
        "project_tools",
        {"action": "write", "path": "legacy.txt", "content": "written"},
    )
    client = _client(_reply(WRITE_NEW), _reply(DELETE_NOTE), _reply(legacy_write))
    await _run(client, session_id, mode, read_only=True)
    assert not (root / "new.txt").exists()
    assert not (root / "legacy.txt").exists()
    assert (root / "note.txt").exists()


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
@pytest.mark.parametrize(
    ("call", "expected"),
    [
        (READ_NOTE, TEXT_IN_A),
        (("list", {"scope": "project"}), "note.txt"),
        (("find", {"scope": "project", "pattern": "*.txt"}), "note.txt"),
        (("grep", {"scope": "project", "query": "only-in"}), TEXT_IN_A),
    ],
)
async def test_a_read_only_subagent_can_still_look_at_the_project(world, mode, call, expected):
    session_id, _ = await _bound(world)
    client = _client(_reply(call))
    await _run(client, session_id, mode, read_only=True)
    assert expected in _results(client)


async def test_the_dispatch_tool_carries_the_limit_all_the_way(world):
    session_id, root = await _bound(world)
    client = _client(_reply(WRITE_NEW))
    parent = _parent(client, session_id, "YOLO")
    result = await subagent_tools.dispatch_subagent(
        goal="只看", identity=A, request_id="parent", model=MODEL, _ctx=parent, read_only=True
    )
    assert "callback_token" in result
    await _settle()
    assert "write" not in _advertised(client)
    assert not (root / "new.txt").exists()


async def test_the_limit_also_holds_when_dispatch_waits_for_the_result(world):
    """沒列 mission_tools 時派子代理改成等做完才回（ADR-0316 PR 2 補記）：只能看照樣一路帶到底。"""
    session_id, root = await _bound(world)
    client = _client(_reply(WRITE_NEW))
    parent = _parent(client, session_id, "YOLO")
    parent.advertised_tools = AdvertisedTools(native=frozenset({"dispatch_subagent"}))
    result = await subagent_tools.dispatch_subagent(
        goal="只看", identity=A, request_id="parent", model=MODEL, _ctx=parent, read_only=True
    )
    assert "in-process-sync" in result
    assert "callback_token" not in result
    assert "write" not in _advertised(client)
    assert not (root / "new.txt").exists()


async def test_the_limit_also_holds_when_a_listed_tool_is_called(world):
    """工具清單之外的第二道：就算 write 在清單上，執行時的決策表也要擋。"""
    session_id, root = await _bound(world)
    client = _client(_reply(WRITE_NEW))
    parent = _parent(client, session_id, "YOLO")
    writable = subagent_tools.SubagentScope("proj-a", has_project=True)
    limited = subagent_tools.SubagentScope("proj-a", has_project=True, read_only=True)
    request = await subagent_tools._assemble_subagent_request(
        goal="照指示做", sub_identity=SUB, base_ctx=parent, model=MODEL, scope=writable
    )
    assert "write" in {tool["function"]["name"] for tool in request.tools}
    await subagent_tools._run_assembled(
        request, SUB, "parent:sub", parent, "照指示做", limited, []
    )
    assert not (root / "new.txt").exists()


@pytest.mark.parametrize("limited_first", [True, False])
async def test_each_subagent_in_a_group_has_its_own_limit(world, limited_first):
    session_id, root = await _bound(world)
    limited = {"goal": "LIMITED-TASK", "read_only": True}
    writable = {"goal": "WRITABLE-TASK"}
    tools_seen: dict[str, set[str]] = {}

    async def create(**kwargs: Any) -> MagicMock:
        # 同時跑，順序不固定：看任務內容決定回應，不靠呼叫順序
        messages = kwargs["messages"]
        first = messages[0]["content"]
        prompt = first if isinstance(first, str) else "".join(b.get("text", "") for b in first)
        name = "LIMITED-TASK" if "LIMITED-TASK" in prompt else "WRITABLE-TASK"
        if len(messages) > 1:
            return _reply(text="完成")
        tools_seen[name] = {tool["name"] for tool in kwargs.get("tools", [])}
        return _reply(("write", {"scope": "project", "path": f"{name}.txt", "content": "x"}))

    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=create)
    results = await subagent_tools.run_subagent_group(
        subtasks=[limited, writable] if limited_first else [writable, limited],
        parent_identity=A,
        parent_request_id="parent",
        base_ctx=_parent(client, session_id, "YOLO"),
        model=MODEL,
    )
    assert [result["status"] for result in results] == ["DONE", "DONE"]
    assert not (root / "LIMITED-TASK.txt").exists()
    assert (root / "WRITABLE-TASK.txt").exists()
    assert "write" not in tools_seen["LIMITED-TASK"]
    assert "write" in tools_seen["WRITABLE-TASK"]


# ── 沒綁專案：只能看（第 144 項甲，ADR-0309 修訂）──────────────────
# 子代理用臨時身分，個人空間與記憶都記在它身上，結束後沒人看得到；
# 對話沒綁專案時寫的檔只會落在那裡，所以一律只能看，要交回的內容寫在回報裡。

@pytest.fixture
def personal_name() -> str:
    """每個測試自己的檔名：沙盒的資料夾整輪共用，別的測試留下的檔不能算進來."""
    return f"PERSONAL-{uuid.uuid4().hex}.txt"


def _write_personal(name: str) -> tuple[str, dict]:
    return ("write", {"scope": "personal", "path": name, "content": "x"})


async def _unbound(kind: str) -> str | None:
    """沒綁專案的四種對話：沒綁、佔位值（心跳的家）、綁了但路徑解析不到、沒有對話."""
    if kind == "none":
        await seed("chat-free")
        return "chat-free"
    if kind == "placeholder":
        await seed("chat-home", project_id="default")
        return "chat-home"
    if kind == "unresolvable":
        await seed("chat-gone", project_id="proj-gone")  # 資料列不在：路徑解析不到
        return "chat-gone"
    return None


def _personal_writes(name: str) -> list[Path]:
    return list(Path(get_app_data_dir()).rglob(name))


UNBOUND = ["none", "placeholder", "unresolvable", "no-session"]


@pytest.mark.parametrize("kind", UNBOUND)
async def test_without_a_project_a_subagent_only_sees_tools_that_read(world, kind):
    client = _client()
    await _run(client, await _unbound(kind), "YOLO")
    advertised = _advertised(client)
    assert set(READS) <= advertised
    assert not set(CHANGES) & advertised


@pytest.mark.parametrize("kind", UNBOUND)
async def test_without_a_project_a_subagent_cannot_write_to_its_own_space(
    world, kind, personal_name
):
    await _run(_client(_reply(_write_personal(personal_name))), await _unbound(kind), "YOLO")
    assert _personal_writes(personal_name) == []


async def test_with_a_project_the_subagent_still_writes(world, personal_name):
    """對照組：綁了專案的照舊能寫（上面那個測試真的看得到寫進去的檔）."""
    session_id, _ = await _bound(world)
    await _run(_client(_reply(_write_personal(personal_name))), session_id, "YOLO")
    assert len(_personal_writes(personal_name)) == 1


async def test_without_a_project_a_plain_false_still_means_read_only(world, personal_name):
    """派工時明確給 read_only=false 也一樣：沒專案就只能看."""
    session_id = await _unbound("none")
    client = _client(_reply(_write_personal(personal_name)))
    parent = _parent(client, session_id, "YOLO")
    parent.advertised_tools = AdvertisedTools(native=frozenset({"dispatch_subagent"}))
    result = await subagent_tools.dispatch_subagent(
        goal="寫一個檔", identity=A, request_id="parent", model=MODEL, _ctx=parent,
        read_only=False,
    )  # fmt: skip
    assert "in-process-sync" in result
    assert "write" not in _advertised(client)
    assert _personal_writes(personal_name) == []


async def test_without_a_project_a_background_subagent_is_read_only_too(world, personal_name):
    """背景派出（先回憑證、之後再交結果）那條路也一樣."""
    session_id = await _unbound("none")
    client = _client(_reply(_write_personal(personal_name)))
    parent = _parent(client, session_id, "YOLO")
    result = await subagent_tools.dispatch_subagent(
        goal="寫一個檔", identity=A, request_id="parent", model=MODEL, _ctx=parent,
        read_only=False,
    )  # fmt: skip
    assert "callback_token" in result
    await _settle()
    assert "write" not in _advertised(client)
    assert _personal_writes(personal_name) == []


async def test_without_a_project_every_subagent_in_a_group_is_read_only(world, personal_name):
    session_id = await _unbound("none")
    tools_seen: list[set[str]] = []

    async def create(**kwargs: Any) -> MagicMock:
        if len(kwargs["messages"]) > 1:
            return _reply(text="完成")
        tools_seen.append({tool["name"] for tool in kwargs.get("tools", [])})
        return _reply(_write_personal(personal_name))

    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=create)
    results = await subagent_tools.run_subagent_group(
        subtasks=[{"goal": "第一件"}, {"goal": "第二件", "read_only": False}],
        parent_identity=A,
        parent_request_id="parent",
        base_ctx=_parent(client, session_id, "YOLO"),
        model=MODEL,
    )
    assert [result["status"] for result in results] == ["DONE", "DONE"]
    assert len(tools_seen) == 2
    assert all("write" not in seen for seen in tools_seen)
    assert _personal_writes(personal_name) == []


@pytest.mark.parametrize("kind", UNBOUND)
async def test_without_a_project_the_scope_is_read_only_and_runs_no_commands(world, kind):
    """沒專案時這個子代理只能看，也不能跑指令（有人在場、模式是 Auto 也一樣）."""
    session_id = await _unbound(kind)
    parent = _parent(_client(), session_id, "Auto", resumable_stream=True)
    scope = await subagent_tools._subagent_scope(parent, SUB, False, "stream-1")
    assert scope.read_only is True
    assert scope.has_project is False
    assert scope.project_commands is False


@pytest.mark.parametrize("read_only", [False, True])
async def test_without_a_project_the_prompt_says_so_once(world, read_only):
    client = _client()
    await _run(client, await _unbound("none"), read_only=read_only)
    prompt = _prompt(client)
    assert subagent_tools.NO_PROJECT_NOTE in prompt
    assert subagent_tools.READ_ONLY_NOTE not in prompt
    assert subagent_tools.PROJECT_NOTE not in prompt


def test_both_dispatch_tools_tell_the_soul_about_the_rule():
    """給靈魂的說明（ADR-0309 決定 7 放在工具描述）：兩個派工工具都寫了這條規則."""
    assert NO_PROJECT_DISPATCH_RULE in DISPATCH_SUBAGENT_SCHEMA["function"]["description"]
    assert NO_PROJECT_GROUP_RULE in DISPATCH_SUBAGENT_GROUP_SCHEMA["function"]["description"]
    assert "dispatch_subagent" in NO_PROJECT_GROUP_RULE  # 群組指回單一派工那句
    assert "只能查看" in NO_PROJECT_GROUP_RULE
    read_only = DISPATCH_SUBAGENT_SCHEMA["function"]["parameters"]["properties"]["read_only"]
    assert "沒綁專案" in read_only["description"]


def _decision(tool: str, mode: str, *, read_only: bool, action: str | None = None) -> str:
    context = PolicyContext(
        actor=SUB,
        resource=tool,
        action="tool_call",
        environment={"auth_level": mode, "read_only_run": read_only, "tool_action": action},
    )
    return permission_service.policies.evaluate(context).effect


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
@pytest.mark.parametrize("tool", [*CHANGES, "tool-nobody-classified"])
def test_the_decision_table_refuses_anything_that_is_not_read_only(mode, tool):
    assert _decision(tool, mode, read_only=True) == "DENY"


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
@pytest.mark.parametrize("tool", READS)
def test_the_decision_table_keeps_allowing_reads(mode, tool):
    assert _decision(tool, mode, read_only=True) == "ALLOW"


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
def test_a_tool_with_read_and_write_actions_is_judged_by_the_action(mode):
    assert _decision("vault_tools", mode, read_only=True, action="write") == "DENY"
    assert _decision("vault_tools", mode, read_only=True, action="read") == "ALLOW"


def test_a_command_counts_as_changing_things():
    context = PolicyContext(
        actor=SUB,
        resource="ls",
        action="terminal_execute",
        environment={"auth_level": "YOLO", "read_only_run": True},
    )
    assert permission_service.policies.evaluate(context).effect == "DENY"


def test_without_the_limit_the_table_is_unchanged():
    assert _decision("write", "YOLO", read_only=False) == "ALLOW"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (None, False),
        (False, False),
        (True, True),
        ("false", True),
        ("true", True),
        (0, True),
        (1, True),
    ],
)
async def test_only_a_plain_false_or_nothing_means_writable(monkeypatch, given, expected):
    seen: dict[str, Any] = {}

    async def deliver(**kwargs: Any) -> None:
        seen.update(kwargs)

    monkeypatch.setattr(subagent_tools, "_run_and_deliver", deliver)
    result = await subagent_tools.dispatch_subagent(
        goal="做事", identity=A, request_id="r", _ctx=PipelineContext(), read_only=given
    )
    assert "callback_token" in result
    await _settle()
    assert seen["read_only"] is expected


async def _settle() -> None:
    while tasks := _subagent_tasks():
        await next(iter(tasks))


def _subagent_tasks() -> set[Any]:
    """背景子代理經 spawn_logged 開（ADR-0323）。"""
    return {t for t in task_utils._background_tasks if t.get_name().startswith("subagent:")}


# ── 給子代理的提示 ───────────────────────────────────────────────


def _prompt(client: MagicMock) -> str:
    content = client.messages.create.call_args_list[0].kwargs["messages"][0]["content"]
    return content if isinstance(content, str) else "".join(b.get("text", "") for b in content)


async def test_the_prompt_mentions_the_project_without_its_real_path(world):
    session_id, root = await _bound(world)
    client = _client()
    await _run(client, session_id)
    prompt = _prompt(client)
    assert subagent_tools.PROJECT_NOTE in prompt
    assert subagent_tools.READ_ONLY_NOTE not in prompt
    assert str(root) not in prompt


@pytest.mark.parametrize(("read_only", "reminded"), [(False, True), (True, False)])
async def test_a_writable_subagent_is_told_its_own_space_is_private(world, read_only, reminded):
    """綁了專案、能寫的才提醒：要交回的檔案寫在專案裡，個人空間派它的主代理看不到（第 144 項）。

    只能看的不放這句，免得和「你只能查看」矛盾。
    """
    session_id, _ = await _bound(world)
    client = _client()
    await _run(client, session_id, read_only=read_only)
    prompt = _prompt(client)
    assert ('scope="personal"' in prompt) is reminded
    assert ("要交回的檔案寫在專案裡" in prompt) is reminded
    assert ("派你的主代理看不到" in prompt) is reminded


async def test_the_prompt_says_read_only_when_it_is(world):
    session_id, _ = await _bound(world)
    client = _client()
    await _run(client, session_id, read_only=True)
    assert subagent_tools.READ_ONLY_NOTE in _prompt(client)


async def test_a_conversation_without_a_real_project_gets_no_project_hint(world):
    await seed("chat-default", project_id="default")
    client = _client()
    await _run(client, "chat-default")
    assert subagent_tools.PROJECT_NOTE not in _prompt(client)
