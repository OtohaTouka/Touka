"""子代理看得到對話綁定的專案；靈魂可以限制成只能看（ADR-0309）。

整條路都是真的：資料庫裡的對話與專案、子代理的組裝與執行、工具清單、權限判定、
檔案工具。只有模型的回應是假的，所以組裝和執行兩個 ctx 只寫了其中一個也抓得到。
"""

from __future__ import annotations

import asyncio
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
from src.services.git_turn_changes import TurnFilesTracker
from src.services.permission_service import permission_service
from src.services.resource_manager import resource_manager
from src.tools import file_verbs, subagent_tools
from src.tools.builtin import tool_registry
from src.tools.builtin.schemas import (
    DISPATCH_SUBAGENT_GROUP_SCHEMA,
    DISPATCH_SUBAGENT_SCHEMA,
    MANUAL_GROUP_RULE,
    MANUAL_SUBAGENT_RULE,
    NO_PROJECT_DISPATCH_RULE,
    NO_PROJECT_GROUP_RULE,
    SUBAGENT_WRITE_RULE,
)
from src.tools.file_verbs import FILE_VERB_SCHEMAS, file_verb_schema
from src.tools.vault_tools import vault_tools
from src.utils import async_db, task_utils
from src.utils.presence import is_subagent_run, subagent_cannot_write
from src.utils.touka_dirs import LINKED_ROOT, PROTECTED_LOCATION

from tests.helpers.claude_stream import delegate_stream_to_create
from tests.support.real_git import real_git
from tests.support.session_scope import A, seed
from tests.support.session_scope import scope_db as scope_db

MODEL = "claude-3-5-sonnet"
TEXT_IN_A = "only-in-project-a"
OTHER = "only-in-project-b"
SUB = AgentIdentity.for_role("__subagent_probe__", "Subagent")
# 不是子代理、也不是靈魂的代理人：個人空間和子代理同一種位置（custom/<id>/drive）
ORDINARY = AgentIdentity.for_role("ordinary_probe_agent", "Debugger")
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
    assert "outside what Touka can reach" in results  # 開發者通道回報 #2：不說「找不到」
    assert TEXT_IN_A not in results
    assert tmp_path.name not in results  # 不帶專案的實際路徑（A-fix）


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
    client = _client(_reply(_write_personal(personal_name)))
    await _run(client, await _unbound(kind), "YOLO")
    assert _personal_writes(personal_name) == []
    assert "write" not in _advertised(client)  # 是「只能看」先擋（沒列 write）
    assert _subagent_refusals(client) == []  # 不是第 147 項那關


async def test_an_ordinary_agent_still_writes_its_own_space(world, personal_name):
    """對照組：不是子代理的代理人經同一個 write 工具寫個人空間照常寫得進去（第 147 項起綁了專案的

    子代理也寫不進去），而且落在和子代理同一種位置（``custom/<id>/drive``）：「沒檔」的斷言真的看得到。
    """
    ctx = PipelineContext(identity=ORDINARY, agent_id=ORDINARY.agent_id)
    result = await tool_registry["write"](
        scope="personal", path=personal_name, content="x", identity=ORDINARY,
        agent_id=ORDINARY.agent_id, _ctx=ctx,
    )  # fmt: skip
    assert str(result).startswith("Success"), result
    found = _personal_writes(personal_name)
    assert len(found) == 1
    assert "/custom/ordinary_probe_agent/drive/" in found[0].as_posix()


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
    assert _subagent_refusals(client) == []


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
    assert _subagent_refusals(client) == []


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


# ── 綁了專案：只能寫專案（第 147 項甲，ADR-0309 修訂）───────────────
# 綁了專案的子代理寫 personal（或 legacy）一樣只會留在它臨時身分的資料夾，派它的人看不到；
# 執行時擋（檔案動詞與舊 vault_tools 橋），工具清單的寫入範圍也只列 project。讀照舊。
# 反面一律用 YOLO：Manual 沒人能核准、Auto 先送審查員，會被別的原因先擋。

UNWRITABLE = ("personal", "legacy")
WRITE_VERBS = ("write", "edit", "insert", "undo", "delete")


def _write_call(verb: str, scope: str, path: str) -> tuple[str, dict]:
    extra = {
        "write": {"content": "x"},
        "edit": {"old_str": "a", "new_str": "b"},
        "insert": {"line": 1, "text": "x"},
        "undo": {},
        "delete": {},
    }[verb]
    return (verb, {"scope": scope, "path": path, **extra})


def _payloads(client: MagicMock) -> list[dict[str, Any]]:
    """模型收到的工具結果裡，能解析成 JSON 物件的那些（結構化錯誤）。"""
    found: list[dict[str, Any]] = []
    for block in json.loads(_results(client)):
        content = block.get("content")
        texts = [content] if isinstance(content, str) else [
            part.get("text", "") for part in content or [] if isinstance(part, dict)
        ]
        for text in texts:
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                continue
            if isinstance(parsed, dict):
                found.append(parsed)
    return found


def _subagent_refusals(client: MagicMock) -> list[str]:
    return [
        payload.get("denied_scope")
        for payload in _payloads(client)
        if payload.get("error_class") == "permission_denied" and payload.get("reason") == "subagent"
    ]


def _scope_prop(client: MagicMock, verb: str) -> dict[str, Any]:
    tools = client.messages.create.call_args_list[0].kwargs["tools"]
    tool = next(tool for tool in tools if tool["name"] == verb)
    return tool["input_schema"]["properties"]["scope"]


@pytest.mark.parametrize("scope", UNWRITABLE)
async def test_a_bound_subagent_cannot_write_its_own_space(world, scope, personal_name):
    session_id, _ = await _bound(world)
    client = _client(_reply(_write_call("write", scope, personal_name)))
    await _run(client, session_id, "YOLO")
    assert _subagent_refusals(client) == [scope]
    assert _personal_writes(personal_name) == []


@pytest.mark.parametrize("verb", WRITE_VERBS)
async def test_every_write_verb_is_refused_in_its_own_space(world, verb, personal_name):
    session_id, _ = await _bound(world)
    client = _client(_reply(_write_call(verb, "personal", personal_name)))
    await _run(client, session_id, "YOLO")
    assert _subagent_refusals(client) == ["personal"]


async def test_a_bound_subagent_still_reads_its_own_space_and_writes_the_project(world):
    session_id, root = await _bound(world)
    client = _client(_reply(("list", {"scope": "personal"}), WRITE_NEW))
    await _run(client, session_id, "YOLO")
    assert _subagent_refusals(client) == []
    assert (root / "new.txt").exists()


async def test_a_bound_subagent_is_offered_only_the_project_to_write(world):
    session_id, _ = await _bound(world)
    client = _client()
    await _run(client, session_id, "YOLO")
    for verb in WRITE_VERBS:
        scope = _scope_prop(client, verb)
        assert scope["enum"] == ["project"], verb
        for hidden in UNWRITABLE:
            assert file_verbs._SCOPE_LABELS[hidden] not in scope["description"], verb
        assert "edit_soul" in scope["description"], verb  # 「soul 不可寫」那句留著
    for verb in READS:
        assert "personal" in _scope_prop(client, verb)["enum"], verb


@pytest.fixture
def engine(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Memory 的檔案庫引擎：被叫到就表示真的讀寫了。"""
    backend = AsyncMock(return_value="ok")
    monkeypatch.setattr("src.tools.vault_tools.memory_vault_impl", backend)
    return backend


@pytest.mark.parametrize("action", ["write", "append", "str_replace", "delete"])
async def test_the_old_vault_tool_refuses_a_subagent_even_without_a_ctx(engine, action):
    """舊 shim 直接呼叫、沒有 ctx：看身分角色也擋，引擎沒被叫到."""
    result = await vault_tools(vault="personal", action=action, path="x.txt", identity=SUB)
    payload = json.loads(result)
    assert (payload["reason"], payload["denied_scope"]) == ("subagent", "personal")
    engine.assert_not_awaited()


@pytest.mark.parametrize("action", ["read", "list", "grep", "find"])
async def test_the_old_vault_tool_still_lets_a_subagent_read(engine, action):
    await vault_tools(vault="personal", action=action, path="x.txt", identity=SUB)
    engine.assert_awaited_once()


@pytest.mark.parametrize("verb", WRITE_VERBS)
async def test_the_file_verbs_refuse_a_subagent_even_without_a_ctx(
    monkeypatch, verb, personal_name
):
    """只驗檔案動詞那一關：橋換成間諜，擋下時連橋都沒被叫到."""
    bridge = AsyncMock(return_value="Success: written")
    monkeypatch.setattr("src.tools.file_verbs.vault_tools", bridge)
    _, args = _write_call(verb, "personal", personal_name)
    result = await tool_registry[verb](**args, identity=SUB)
    assert json.loads(result)["reason"] == "subagent"
    bridge.assert_not_awaited()


@pytest.mark.parametrize("verb", READS)
async def test_the_file_verbs_still_let_a_subagent_read_without_a_ctx(monkeypatch, verb):
    """沒有 ctx 的直接呼叫：讀的動詞照常交給橋（同一個間諜）."""
    bridge = AsyncMock(return_value="--- Read x.txt ---\nx")
    monkeypatch.setattr("src.tools.file_verbs.vault_tools", bridge)
    args = {"read": {"path": "x.txt"}, "list": {}, "find": {"pattern": "*"}, "grep": {"query": "x"}}
    await tool_registry[verb](scope="personal", **args[verb], identity=SUB)
    bridge.assert_awaited_once()


@pytest.mark.parametrize(
    ("ctx", "identity", "expected"),
    [
        ({"subagent_run": True}, A, True),  # 執行器標了子代理
        ({"subagent_run": "yes"}, A, False),  # 只認 True
        ({}, SUB, True),  # 子代理角色（只在派出時給）
        (None, SUB, True),  # 沒有 ctx 的直接呼叫也算
        (None, A, False),
        ({}, ORDINARY, False),
        ({}, None, False),
        (PipelineContext(subagent_run=True), None, True),
    ],
)
def test_who_counts_as_a_subagent(ctx, identity, expected):
    assert is_subagent_run(ctx, identity) is expected


@pytest.mark.parametrize("vault", ["personal", "legacy", "project", "soul", "other"])
def test_only_personal_and_legacy_are_closed_to_subagents(vault):
    closed = vault in UNWRITABLE
    assert subagent_cannot_write(vault, ctx={"subagent_run": True}, identity=None) is closed
    assert subagent_cannot_write(vault, ctx=None, identity=SUB) is closed
    assert subagent_cannot_write(vault, ctx={}, identity=A) is False


@pytest.mark.parametrize("incognito", [False, True])
@pytest.mark.parametrize("subagent", [False, True])
def test_file_verb_scopes_for_each_kind_of_turn(incognito, subagent):
    """無痕拿掉 legacy（讀寫都拿）；子代理的寫入動詞再拿掉 personal、legacy；共用的 schema 不動."""
    before = json.dumps(FILE_VERB_SCHEMAS, sort_keys=True)
    for schema in FILE_VERB_SCHEMAS:
        name = schema["function"]["name"]
        offered = file_verb_schema(name, schema, incognito=incognito, subagent=subagent)
        original = schema["function"]["parameters"]["properties"]["scope"]["enum"]
        hidden = ({"legacy"} if incognito else set()) | (
            set(UNWRITABLE) if subagent and name in WRITE_VERBS else set()
        )
        scope = offered["function"]["parameters"]["properties"]["scope"]
        assert scope["enum"] == [item for item in original if item not in hidden], name
        assert offered["function"]["parameters"].get("required") == schema["function"][
            "parameters"
        ].get("required")
        if not hidden:
            assert offered is schema
    assert json.dumps(FILE_VERB_SCHEMAS, sort_keys=True) == before


def test_other_tools_pass_through_unchanged():
    other = {"type": "function", "function": {"name": "research", "parameters": {}}}
    assert file_verb_schema("research", other, incognito=True, subagent=True) is other


def test_truthy_flags_work_like_booleans():
    """呼叫端傳的不是 bool 也不會查不到表、讓整個工具清單壞掉（兩個旗標都轉）."""
    by_name = {schema["function"]["name"]: schema for schema in FILE_VERB_SCHEMAS}
    read, write = by_name["read"], by_name["write"]
    assert file_verb_schema("read", read, incognito="yes", subagent=None) == file_verb_schema(
        "read", read, incognito=True, subagent=False
    )
    offered = file_verb_schema("write", write, incognito=None, subagent="yes")
    assert offered["function"]["parameters"]["properties"]["scope"]["enum"] == ["project"]
    assert file_verb_schema("write", write, incognito=None, subagent="") is write


def test_both_dispatch_tools_tell_the_soul_about_the_rule():
    """給靈魂的說明（ADR-0309 決定 7 放在工具描述）：兩個派工工具都寫了這條規則."""
    assert NO_PROJECT_DISPATCH_RULE in DISPATCH_SUBAGENT_SCHEMA["function"]["description"]
    assert NO_PROJECT_GROUP_RULE in DISPATCH_SUBAGENT_GROUP_SCHEMA["function"]["description"]
    for schema in (DISPATCH_SUBAGENT_SCHEMA, DISPATCH_SUBAGENT_GROUP_SCHEMA):  # 第 147 項
        assert SUBAGENT_WRITE_RULE in schema["function"]["description"]
    assert "只能寫專案" in SUBAGENT_WRITE_RULE
    assert "dispatch_subagent" in NO_PROJECT_GROUP_RULE  # 群組指回單一派工那句
    assert "只能查看" in NO_PROJECT_GROUP_RULE
    read_only = DISPATCH_SUBAGENT_SCHEMA["function"]["parameters"]["properties"]["read_only"]
    assert "沒綁專案" in read_only["description"]


def test_both_dispatch_tools_say_writable_subagents_cannot_work_in_manual():
    """開發者通道回報 #3：Manual 下可寫的子代理寫檔、跑指令都被拒，派之前看得出來。"""
    assert MANUAL_SUBAGENT_RULE in DISPATCH_SUBAGENT_SCHEMA["function"]["description"]
    assert MANUAL_GROUP_RULE in DISPATCH_SUBAGENT_GROUP_SCHEMA["function"]["description"]
    for phrase in ("Manual", "寫檔", "跑指令", "拒", "Auto 或 YOLO", "只能看"):
        assert phrase in MANUAL_SUBAGENT_RULE
    assert "dispatch_subagent" in MANUAL_GROUP_RULE  # 群組指回單一派工那句


@pytest.mark.parametrize(
    ("mode", "read_only", "extra", "told"),
    [
        ("Manual", False, {}, True),
        ("Auto", False, {"incognito": True}, True),  # 無痕一律 Manual
        ("Auto", False, {}, False),
        ("YOLO", False, {}, False),
        ("Manual", True, {}, False),  # 只能看的不受影響
    ],
)
async def test_a_writable_subagent_in_manual_is_reported_as_unable_to_write(
    world, mode, read_only, extra, told
):
    """派出時的提醒跟著結果回給靈魂；只是提醒，寫入照舊由政策擋（回報 #3）。"""
    session_id, _ = await _bound(world)
    notices: list[dict[str, Any]] = []
    await subagent_tools._run_subagent(
        goal="照指示做",
        parent_identity=A,
        parent_request_id="parent",
        base_ctx=_parent(_client(), session_id, mode, **extra),
        model=MODEL,
        read_only=read_only,
        notices=notices,
    )
    notes = subagent_tools._notice_notes(notices)
    assert (subagent_tools.SUBAGENT_MANUAL_WRITES in notes) is told


async def test_without_a_project_manual_adds_no_write_reminder(world):
    notices: list[dict[str, Any]] = []
    await subagent_tools._run_subagent(
        goal="照指示做",
        parent_identity=A,
        parent_request_id="parent",
        base_ctx=_parent(_client(), await _unbound("none"), "Manual"),
        model=MODEL,
        notices=notices,
    )
    assert subagent_tools.SUBAGENT_MANUAL_WRITES not in subagent_tools._notice_notes(notices)


async def test_the_soul_sees_the_manual_reminder_in_the_dispatch_result(world):
    session_id, root = await _bound(world)
    result = await subagent_tools.dispatch_subagent(
        goal="寫一個檔",
        identity=A,
        request_id="parent",
        model=MODEL,
        _ctx=_parent(_client(_reply(WRITE_NEW)), session_id, "Manual"),
    )
    assert subagent_tools.SUBAGENT_MANUAL_WRITES in result
    assert not (root / "new.txt").exists()  # 寫入照舊被擋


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
    """看同步那條路收到的參數：背景那條一律只能看（ADR-0341 修訂），看不出解讀."""
    seen: dict[str, Any] = {}

    async def wait(**kwargs: Any) -> str:
        seen.update(kwargs)
        return "{}"

    monkeypatch.setattr(subagent_tools, "_dispatch_and_wait", wait)
    ctx = PipelineContext()
    ctx.advertised_tools = AdvertisedTools(native=frozenset({"dispatch_subagent"}))
    await subagent_tools.dispatch_subagent(
        goal="做事", identity=A, request_id="r", _ctx=ctx, read_only=given
    )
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
    assert (subagent_tools.PROJECT_WRITE_NOTE in _prompt(client)) is reminded
    assert "要交回的檔案寫在專案裡" in subagent_tools.PROJECT_WRITE_NOTE
    assert "不能寫個人空間" in subagent_tools.PROJECT_WRITE_NOTE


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


# ── 能改專案的子代理在派它的那一回合做完（ADR-0341 修訂，sub-wait）─────────────
# 綁了專案、沒指定只能看：dispatch_subagent 等它做完才回，它改的檔才會在那一回合的卡片上。
# 只能看的照舊先回憑證；背景那條路一律只能看開跑（派出時與開跑時專案解析結果可能不同）。
# 這裡的 _parent 沒有工具清單，_can_await_later 為真：不等的話就會走背景。


@pytest.mark.parametrize("mode", ["Manual", "Auto", "YOLO"])
async def test_a_subagent_that_can_change_the_project_finishes_before_dispatch_returns(world, mode):
    """Manual 下它的寫入會被拒（沒人能核准），照樣等：派出時不猜政策結果."""
    session_id, root = await _bound(world)
    client = _client(_reply(WRITE_NEW))
    before = _subagent_tasks()  # 只看這次派出的：別的測試留下的背景工作不算
    result = await subagent_tools.dispatch_subagent(
        goal="寫一個檔", identity=A, request_id="parent", model=MODEL,
        _ctx=_parent(client, session_id, mode),
    )  # fmt: skip
    assert "in-process-sync" in result
    assert "callback_token" not in result
    assert subagent_tools._PROJECT_WRITE_WAIT in result
    assert _subagent_tasks() - before == set()
    assert (root / "new.txt").exists() is (mode != "Manual")


async def test_a_heartbeat_subagent_that_can_change_the_project_also_finishes_first(world):
    session_id, root = await _bound(world)
    client = _client(_reply(WRITE_NEW))
    parent = _parent(client, session_id, "YOLO", heartbeat_run=True, enable_autonomy=True)
    parent.advertised_tools = AdvertisedTools(
        native=frozenset({"dispatch_subagent", "mission_tools"})
    )
    result = await subagent_tools.dispatch_subagent(
        goal="寫一個檔", identity=A, request_id="parent", model=MODEL, _ctx=parent
    )
    assert "in-process-sync" in result
    assert (root / "new.txt").exists()


async def test_a_read_only_subagent_still_runs_in_the_background(world):
    """靈魂自己要只能看：照舊先回憑證，回覆不多說明."""
    session_id, root = await _bound(world)
    client = _client(_reply(WRITE_NEW))
    result = await subagent_tools.dispatch_subagent(
        goal="只看", identity=A, request_id="parent", model=MODEL,
        _ctx=_parent(client, session_id, "YOLO"), read_only=True,
    )  # fmt: skip
    assert "callback_token" in result
    assert subagent_tools._BACKGROUND_READ_ONLY_NOTE not in result
    await _settle()
    assert not (root / "new.txt").exists()


async def test_without_a_project_the_background_reply_says_it_only_looks(world):
    """靈魂沒要只能看、子代理卻只能看（沒綁專案）：回覆寫明（禁令 59）."""
    client = _client()
    result = await subagent_tools.dispatch_subagent(
        goal="寫一個檔", identity=A, request_id="parent", model=MODEL,
        _ctx=_parent(client, await _unbound("none"), "YOLO"),
    )  # fmt: skip
    assert "callback_token" in result
    assert subagent_tools._BACKGROUND_READ_ONLY_NOTE in result
    await _settle()


async def test_a_project_found_only_when_the_subagent_starts_still_leaves_it_read_only(
    world, monkeypatch
):
    """派出時專案一時解析不到（走背景），開跑時又解析到：背景子代理照樣只能看."""
    session_id, root = await _bound(world)
    real = resource_manager.get_project_path
    calls = 0

    async def flaky(project_id: str, identity: AgentIdentity | None = None) -> str | None:
        nonlocal calls
        calls += 1
        return None if calls == 1 else await real(project_id, identity)

    monkeypatch.setattr(resource_manager, "get_project_path", flaky)
    client = _client(_reply(WRITE_NEW))
    result = await subagent_tools.dispatch_subagent(
        goal="寫一個檔", identity=A, request_id="parent", model=MODEL,
        _ctx=_parent(client, session_id, "YOLO"),
    )  # fmt: skip
    assert "callback_token" in result
    await _settle()
    assert calls >= 2  # 開跑時又解析了一次
    prompt = _prompt(client)
    assert subagent_tools.PROJECT_NOTE in prompt  # 開跑時解析到了專案
    assert subagent_tools.READ_ONLY_NOTE in prompt
    assert "write" not in _advertised(client)
    assert not (root / "new.txt").exists()


async def test_the_files_a_subagent_writes_are_on_the_card_of_the_turn_that_sent_it(
    world, monkeypatch
):
    """子代理扣在寫檔前：派工還沒回（那一回合還沒結束）；放行後它寫的檔在這一回合的卡片上."""
    git = real_git(monkeypatch, world.parent / "git-home", ("init.defaultBranch=main",))
    session_id, root = await _bound(world)
    git(root, "init", "-q")
    git(root, "add", "note.txt")
    git(root, "commit", "-q", "-m", "base")
    tracker = TurnFilesTracker("proj-a", str(root))
    await tracker.start()
    holding, release = asyncio.Event(), asyncio.Event()

    async def create(**kwargs: Any) -> MagicMock:
        if len(kwargs["messages"]) > 1:
            return _reply(text="完成")
        holding.set()
        await release.wait()
        return _reply(WRITE_NEW)

    client = MagicMock()
    client.messages.create = AsyncMock(side_effect=create)
    dispatch = asyncio.create_task(
        subagent_tools.dispatch_subagent(
            goal="寫一個檔", identity=A, request_id="parent", model=MODEL,
            _ctx=_parent(client, session_id, "YOLO"),
        )  # fmt: skip
    )
    try:
        await asyncio.wait_for(holding.wait(), timeout=10)
        await asyncio.sleep(0)
        assert not dispatch.done()
        release.set()
        result = await asyncio.wait_for(dispatch, timeout=30)
        assert "in-process-sync" in result
        # 派工一回來就比對（回合在這之後結束）：子代理寫的檔已經在，不靠之後才收的背景工作
        event = await tracker.finish()
    finally:
        release.set()
        await asyncio.wait_for(asyncio.gather(dispatch, return_exceptions=True), timeout=30)
        await _settle()
    assert event is not None
    assert event["state"] == "ok"
    assert [item["path"] for item in event["files"]] == ["new.txt"]
