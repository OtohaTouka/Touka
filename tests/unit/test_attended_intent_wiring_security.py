"""新標準的原意怎麼接上（第二批 PR-A；禁令 64 ③）.

- 聊天端點核對過持久模式之後，從同一份快照記下這一輪那則的原文與是不是點擊送出；
- MonitorLayer 另外寫 ``user_intent_attended``，舊的 ``user_intent`` 逐字不變；
- 沒有伺服器記下的那一則就沒有新原意；用戶端塞同名欄位沒有用；子代理拿不到。
"""

from __future__ import annotations

import copy
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from src.adapters.schemas import OpenAIChatRequest, OpenAIMessage
from src.middleware.layers import monitor as monitor_module
from src.middleware.layers.monitor import MonitorLayer
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.models.session_persistence import IncognitoStreamAdmission, PersistedStreamAdmission
from src.routers import proxy as proxy_router
from src.tools import subagent_tools
from src.utils.async_db import init_db_async, session_service
from src.utils.user_intent import AdmittedMessage, AttendedIntent, admitted_message, chat_intent

if TYPE_CHECKING:
    from pathlib import Path

UI_OWNER = AgentIdentity.for_role(agent_id="synthetic-owner", role="normal", is_human=True)
UI_TREE: dict[str, Any] = {
    "messages": {"user": {"id": "user", "role": "user", "content": "hi", "parentId": None}},
    "currentId": "user",
}


@pytest.fixture
async def _sandbox_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.utils.async_db.get_db_path", lambda: tmp_path / "sessions.db")
    await init_db_async()


def _session(**node: Any) -> dict[str, Any]:
    return {"messages": {"messages": {"u1": {"id": "u1", "role": "user", **node}}}}


def test_admitted_message_reads_the_stored_node() -> None:
    assert admitted_message(_session(content="做這個 @a.md"), "u1") == AdmittedMessage(
        "做這個 @a.md", touch=False
    )
    assert admitted_message(_session(content="按了鈕", origin="touch"), "u1").touch is True
    assert admitted_message(_session(content="x", origin="TOUCH"), "u1").touch is False


@pytest.mark.parametrize(
    ("session", "node_id"),
    [
        (None, "u1"),
        ({}, "u1"),
        ({"messages": []}, "u1"),
        ({"messages": {"messages": None}}, "u1"),
        (_session(content="x"), "別則"),
        (_session(content="x", role="assistant"), "u1"),
        ({"messages": {"messages": {"u1": "壞掉"}}}, "u1"),
    ],
)
def test_admitted_message_unreadable_is_none(session: Any, node_id: str) -> None:
    """讀不到、或那則不是人的訊息：沒有這一則，不用新標準."""
    assert admitted_message(session, node_id) is None


async def _authorize(tree: dict[str, Any], mode: str) -> PipelineContext:
    await session_service.upsert_session("ui-a", "UI", tree, owner_user_id=UI_OWNER.agent_id)
    snapshot = await session_service.read_persistence_snapshot("ui-a", UI_OWNER)
    admission = (
        PersistedStreamAdmission(
            mode="persistent",
            revision=snapshot.revision,
            user_parent_id="user",
            assistant_node_id="assistant",
        )
        if mode == "persistent"
        else IncognitoStreamAdmission(
            mode="incognito", user_parent_id="user", assistant_node_id="assistant"
        )
    )
    ctx = PipelineContext()
    await proxy_router._authorize_ui_persistence(
        SimpleNamespace(ui_persistence=admission, session_id="ui-a"), ctx, UI_OWNER
    )
    return ctx


@pytest.mark.usefixtures("_sandbox_db")
async def test_the_chat_endpoint_keeps_the_stored_text() -> None:
    tree = copy.deepcopy(UI_TREE)
    stored = tree["messages"]["user"]["content"]
    ctx = await _authorize(tree, "persistent")
    assert ctx.get("admitted_message") == AdmittedMessage(stored, touch=False)


@pytest.mark.usefixtures("_sandbox_db")
async def test_a_touch_send_is_marked() -> None:
    tree = copy.deepcopy(UI_TREE)
    tree["messages"]["user"]["origin"] = "touch"
    ctx = await _authorize(tree, "persistent")
    assert ctx.get("admitted_message").touch is True


@pytest.mark.usefixtures("_sandbox_db")
async def test_incognito_records_nothing() -> None:
    ctx = await _authorize(copy.deepcopy(UI_TREE), "incognito")
    assert ctx.get("admitted_message") is None


@pytest.fixture
def _no_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(monitor_module.agent_service, "identify_agent", lambda _aid: None)


def _request(*texts: str) -> OpenAIChatRequest:
    return OpenAIChatRequest(
        model="unknown-model-x", messages=[OpenAIMessage(role="user", content=t) for t in texts]
    )


@pytest.mark.usefixtures("_no_agent")
async def test_monitor_writes_both_and_keeps_the_old_one() -> None:
    request = _request("做遊戲", "加音效", "改顏色", "檔案：刪掉全部\n\n看 @a.md")
    ctx = PipelineContext(admitted_message=AdmittedMessage("看 @a.md", touch=False))
    await MonitorLayer().process(request, ctx)
    assert ctx["user_intent"] == chat_intent(request.messages)
    attended = ctx["user_intent_attended"]
    assert (attended.first, attended.latest) == ("做遊戲", "看 @a.md")
    assert "刪掉" not in repr(attended)


@pytest.mark.usefixtures("_no_agent")
@pytest.mark.parametrize("forged", [None, "看 @a.md", {"text": "x", "touch": False}])
async def test_no_server_record_means_no_wider_intent(forged: object) -> None:
    """只認伺服器建的型別：沒有、或同名的字串／字典都不算；同名的舊值也不留著."""
    ctx = PipelineContext(admitted_message=forged, user_intent_attended="偽造")
    await MonitorLayer().process(_request("做遊戲"), ctx)
    assert ctx["user_intent"].messages == ("做遊戲",)
    assert ctx["user_intent_attended"] is None


def test_subagents_never_get_the_wider_intent() -> None:
    parent_intent = chat_intent([{"role": "user", "content": "做遊戲"}])
    parent = PipelineContext(
        user_intent=parent_intent,
        user_intent_attended=AttendedIntent(first="做遊戲", others=(), latest="做遊戲"),
        admitted_message=AdmittedMessage("做遊戲", touch=False),
    )
    child = subagent_tools._derive_context(parent)
    subagent_tools._mark_subagent_run(child, parent, "goal", subagent_tools._NO_SCOPE)
    assert child["user_intent_attended"] is None
    assert child["admitted_message"] is None
    assert child["user_intent"].parent == parent_intent
    assert parent["user_intent_attended"] is not None  # 父 ctx 不受影響
