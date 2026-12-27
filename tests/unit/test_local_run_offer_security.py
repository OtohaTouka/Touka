"""靈魂看不看得到「在使用者電腦上跑程式」（ADR-0353 PR 6a）：從聊天端點那一步到工具清單.

列工具的時候這一輪的串流還沒建好，所以不能用執行時的那個判斷；列得出來不等於能跑。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from src.middleware.layers import tool as layer_module
from src.middleware.layers.tool import ToolLayer
from src.models.context import PipelineContext
from src.routers import proxy as proxy_router
from src.services import local_execution as execution_module
from src.services.running_commands import TURN_MARK_KEY
from src.tools import subagent_tools
from src.utils.local_bridge_gate import (
    LOCAL_TALK_KEY,
    LOCAL_TURN_KEY,
    LocalTalk,
    LocalTurn,
    Whose,
)
from src.utils.presence import TURN_STREAM_ID

from tests.support.hook_wiring import SOUL
from tests.support.local_turn import FOLDER, LEASE, MARK, PERSON, SESSION, folder_report, local_rig

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from tests.support.local_turn import LocalRig

TOOL = "local_terminal"


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalRig]:
    async with local_rig(tmp_path, monkeypatch) as made:
        yield made


async def _started(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, *, owner: str | None = PERSON, card: bool = True
) -> PipelineContext:
    """真的走一次聊天端點「這段對話是誰的」那一步；串流還沒建."""
    snapshot = SimpleNamespace(
        session={"agent_id": SOUL.agent_id, "owner_user_id": owner}, revision="r1"
    )
    read = AsyncMock(return_value=snapshot)
    monkeypatch.setattr(proxy_router.session_service, "read_persistence_snapshot", read)
    monkeypatch.setattr(proxy_router, "_can_access_session", lambda *_who: True)
    admission = SimpleNamespace(
        mode="persistent", revision="r1", user_parent_id="m1", assistant_node_id="a1"
    )
    request = SimpleNamespace(
        session_id=SESSION, ui_persistence=admission, model=SOUL.agent_id, messages=[]
    )
    ctx = PipelineContext(identity=SOUL)
    for key in ("agent_id", "is_toukasoul", "resumable_stream", "human_principal_id"):
        ctx[key] = rig.ctx[key]
    if card:
        ctx[TURN_MARK_KEY] = rig.ctx[TURN_MARK_KEY]
    bound = SimpleNamespace(agent_id=SOUL.agent_id, owner_user_id=owner)
    binding = AsyncMock(return_value=bound)
    monkeypatch.setattr(proxy_router.session_service, "session_binding", binding)
    ctx["headers"] = {}
    await proxy_router._authorize_request_session(request, ctx, rig.ctx["ui_requester"])
    await proxy_router._authorize_ui_persistence(request, ctx, rig.ctx["ui_requester"])
    assert ctx.get(TURN_STREAM_ID) is None
    return ctx


async def _listed(ctx: PipelineContext, **request: Any) -> tuple[bool, str]:
    """列不列，與沒列時告訴本人的原因."""
    asked = MagicMock(
        model=SOUL.agent_id, tools=[], messages=[], incognito=False, ui_persistence=None
    )
    for key, value in request.items():
        setattr(asked, key, value)
    manager = AsyncMock()
    manager.get_all_tools = AsyncMock(return_value=[])
    manager.registry = MagicMock()
    ctx["protocol_manager"], ctx["is_custom"], ctx["headers"] = manager, False, {}
    await ToolLayer().process(asked, ctx)
    names = [one["function"]["name"] for one in asked.tools]
    reasons = [one["reason"] for one in ctx.get("denied_tools") or [] if one["tool"] == TOOL]
    return TOOL in names, "".join(reasons)


async def test_it_is_listed_before_the_stream_exists(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = await _started(rig, monkeypatch)
    assert ctx[LOCAL_TURN_KEY] == LocalTurn(PERSON, MARK, LEASE)
    assert ctx[LOCAL_TALK_KEY] == LocalTalk(SESSION, Whose.OWN, web=True)
    assert await _listed(ctx) == (True, "")


@pytest.mark.parametrize("how", [{"owner": "someone"}, {"owner": None}, {"card": False}], ids=repr)
async def test_not_in_a_conversation_that_is_not_his(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, how: dict[str, Any]
) -> None:
    ctx = await _started(rig, monkeypatch, **how)
    assert ctx.get(LOCAL_TURN_KEY) is None
    assert await _listed(ctx) == (False, "")


async def test_he_is_told_what_is_missing(rig: LocalRig, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = await _started(rig, monkeypatch)
    rig.bridge.accept_report(1, folder_report().model_copy(update={"revision": 2}))
    listed, why = await _listed(ctx)
    assert (listed, "可以跑程式的資料夾" in why) == (False, True)
    rig.bridge.accept_report(1, folder_report(FOLDER).model_copy(update={"revision": 3}))
    assert rig.bridge.request_end_lease(LEASE)
    listed, why = await _listed(await _started(rig, monkeypatch))
    assert (listed, "7 天" in why, "開始租約" in why) == (False, True, True)


async def test_an_older_helper_is_said(rig: LocalRig, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = await _started(rig, monkeypatch)
    monkeypatch.setattr("tests.support.local_turn.VERSION", "0.16.0")
    while rig.bridge.helper_version != "0.16.0":
        await rig.bridge.poll(1, "0.16.0", hold=0)
    listed, why = await _listed(ctx)
    assert (listed, "太舊" in why) == (False, True)
    monkeypatch.setattr(execution_module, "has_another_owner", lambda *_who: True)
    listed, why = await _listed(await _started(rig, monkeypatch))
    assert (listed, "太舊" in why, "別的擁有者" in why) == (False, False, True)


async def test_a_shared_soul_is_said_only_when_it_could_use_it(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(execution_module, "has_another_owner", lambda *_who: True)
    ctx = await _started(rig, monkeypatch)
    ctx["desired_tools"] = ["read"]  # 沒勾這個工具：換靈魂也沒用，不說
    assert await _listed(ctx) == (False, "")
    assert await _listed(await _started(rig, monkeypatch, owner="someone")) == (False, "")


async def test_nothing_is_said_while_the_helper_is_off(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = await _started(rig, monkeypatch)
    monkeypatch.setattr("src.services.local_bridge.ONLINE_WINDOW_SECONDS", -1.0)
    assert await _listed(ctx) == (False, "")


@pytest.mark.parametrize(
    "change", [{"incognito": True}, {"subagent_run": True}, {"heartbeat_run": True}], ids=repr
)
async def test_not_listed_in_other_kinds_of_turns(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any]
) -> None:
    ctx = await _started(rig, monkeypatch)
    for key, value in change.items():
        ctx[key] = value
    assert await _listed(ctx) == (False, "")


async def test_not_listed_when_this_message_is_incognito(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """這一則送出時選了無痕，只有請求上有記號的時候也算."""
    assert await _listed(await _started(rig, monkeypatch), incognito=True) == (False, "")


async def test_a_soul_that_did_not_tick_it(rig: LocalRig, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = await _started(rig, monkeypatch)
    ctx["desired_tools"] = ["read"]
    assert (await _listed(ctx))[0] is False
    ctx = await _started(rig, monkeypatch)
    ctx["desired_tools"] = ["read", TOOL]
    assert (await _listed(ctx))[0] is True


def test_copied_contexts_drop_the_start() -> None:
    """子代理的 ctx 從父 ctx 複製，要清掉；群聊成員的在 ``test_group_round_tools.py``."""
    ctx = PipelineContext(identity=SOUL)
    ctx[LOCAL_TURN_KEY] = LocalTurn(PERSON, MARK, LEASE)
    ctx[LOCAL_TALK_KEY] = LocalTalk(SESSION, Whose.OWN, web=True)
    subagent_tools._mark_subagent_run(ctx, {}, "goal", subagent_tools._NO_SCOPE)
    assert (ctx[LOCAL_TURN_KEY], ctx[LOCAL_TALK_KEY]) == (None, None)


def test_every_tool_on_the_users_computer_goes_through_the_gate() -> None:
    assert {"local_files", TOOL} == layer_module._LOCAL_TOOLS
