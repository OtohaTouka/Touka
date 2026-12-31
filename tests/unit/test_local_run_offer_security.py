"""靈魂看不看得到「在使用者電腦上跑程式」（ADR-0353 PR 6a）：從聊天端點那一步到工具清單.

列工具的時候這一輪的串流還沒建好，所以不能用執行時的那個判斷；列得出來不等於能跑。最後一段是
資料庫剛好忙的時候（ADR-0378 第 14 項）：列工具與附名單先等一下再問，用真的資料庫。
"""

from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from src.adapters.schemas import OpenAIChatRequest, OpenAIMessage
from src.middleware.layers import tool as layer_module
from src.middleware.layers.local_folders import MAY_BE_MORE, LocalFoldersLayer
from src.middleware.layers.tool import ToolLayer
from src.models.context import PipelineContext
from src.routers import proxy as proxy_router
from src.services import local_execution as execution_module
from src.services import local_folder_access as access_module
from src.services import tool_previews as previews_module
from src.services.local_folder_access import LOCAL_BASIS_KEY, Basis
from src.services.local_folder_souls import folder_key
from src.services.running_commands import TURN_MARK_KEY
from src.tools import subagent_tools
from src.tools.builtin import local_helper as files_module
from src.utils import local_bridge_gate as gate_module
from src.utils.local_bridge_gate import (
    ASK_AGAIN_SECONDS,
    LOCAL_TALK_KEY,
    LOCAL_TURN_KEY,
    LocalTalk,
    LocalTurn,
    Whose,
)
from src.utils.presence import TURN_PRESENCE, TURN_STREAM_ID

from tests.support.hook_wiring import SOUL
from tests.support.local_turn import (
    FOLDER,
    LEASE,
    MARK,
    PERSON,
    PLACE,
    SESSION,
    TICK,
    folder_report,
    local_rig,
)
from tests.support.project_in_use import (
    ASKER,
    busy_database,
    busy_when_looked_at,
    change,
    project_rig,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from tests.support.local_turn import LocalRig

TOOL = "local_terminal"
FILES = "local_files"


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
        mode="persistent", revision="r1", user_parent_id="m1", assistant_node_id="a1",
        stored_history=None,
    )
    request = SimpleNamespace(
        session_id=SESSION, ui_persistence=admission, model=SOUL.agent_id, messages=[]
    )
    ctx = PipelineContext(identity=SOUL)
    for key in (
        "agent_id", "is_toukasoul", "resumable_stream", "human_principal_id", TURN_PRESENCE,
    ):  # fmt: skip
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


# --- 資料庫剛好忙的時候 ---

MAIN = f'"{FOLDER}" (this project\'s main folder)'
NOT_THE_PROJECTS = "DELETE FROM project_local_folders"  # 之後這個靈魂一個資料夾都不能用


@pytest.fixture
async def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalRig]:
    """真的資料庫、產品等的時間；開放的那個資料夾只有這段對話的專案有選."""
    async with project_rig(tmp_path, monkeypatch) as made:
        for module in (layer_module, files_module, previews_module):
            for name in ("get_local_bridge", "get_local_pairing_store"):
                monkeypatch.setattr(module, name, made.wiring[name])
            monkeypatch.setattr(module, "has_another_owner", lambda *_who: False)
        monkeypatch.setattr(gate_module, "ASK_AGAIN_SECONDS", ASK_AGAIN_SECONDS)
        yield made


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """問過的每一次「憑什麼能用」；名單和專案都算."""
    asked: list[Any] = []
    real = access_module.basis_of

    def noted(asker: Any, *args: Any, **more: Any) -> Any:
        asked.append(asker)
        return real(asker, *args, **more)

    monkeypatch.setattr(access_module, "basis_of", noted)
    return asked


def _request(*, incognito: bool = False) -> OpenAIChatRequest:
    return OpenAIChatRequest(
        model=SOUL.agent_id,
        messages=[OpenAIMessage(role="user", content="hi")],
        incognito=incognito,
    )


def _seen(request: OpenAIChatRequest) -> tuple[set[str], str]:
    """列了哪些電腦上的工具，和模型讀到的全部文字."""
    names = {one["function"]["name"] for one in request.tools or []}
    return names & {FILES, TOOL}, "\n".join(str(one.content) for one in request.messages)


async def _turn(ctx: PipelineContext, *, incognito: bool = False) -> tuple[set[str], str]:
    """列工具、附名單兩層都走."""
    request = _request(incognito=incognito)
    await ToolLayer().process(request, ctx)
    await LocalFoldersLayer().process(request, ctx)
    return _seen(request)


async def _use(rig: LocalRig) -> set[str]:
    """真的叫這兩個工具，兩個都被拒絕；回原因."""
    said = [
        await rig.run(),
        await files_module.local_files(
            action="read", path=f"{FOLDER}/a.txt", _ctx=rig.ctx, model=SOUL.agent_id
        ),
    ]
    assert not {"run", "read"} & {job.action for job in rig.helper.jobs}
    return {json.loads(one.removeprefix("❌ "))["reason"] for one in said}


@pytest.mark.parametrize(
    ("lease", "ticked"),
    [(True, []), (False, []), (True, [FILES]), (True, [TOOL])],
    ids=["no_list", "no_lease", "only_files", "only_programs"],
)
async def test_a_short_write_does_not_offer_what_it_may_not_use(
    project: LocalRig, monkeypatch: pytest.MonkeyPatch, lease: bool, ticked: list[str]
) -> None:
    """看檔案不用租約，一樣要等；靈魂有自己的工具清單時，勾了一個就要等."""
    await change(NOT_THE_PROJECTS)
    assert lease or project.bridge.request_end_lease(LEASE)
    ctx = await _started(project, monkeypatch)
    ctx["desired_tools"] = ticked
    async with busy_when_looked_at(monkeypatch, 0.1) as looks:
        tools, said = await _turn(ctx)
    assert len(looks) > 1  # 第一次真的碰到鎖
    assert tools == set()
    for tool in ticked or [FILES, TOOL]:
        assert re.search(rf"{tool}（原因：[^\n]*還沒有給這個靈魂用", said)
    assert FOLDER not in said


@pytest.mark.parametrize("picked", [False, True])
async def test_a_short_write_does_not_lose_the_projects_folder(
    project: LocalRig, monkeypatch: pytest.MonkeyPatch, picked: bool
) -> None:
    """靈魂自己也被挑到的一樣：還沒查到專案選了哪些，就還沒問完."""
    if picked:
        await project.souls.add(PERSON, folder_key(PLACE), FOLDER, [SOUL.agent_id])
    ctx = await _started(project, monkeypatch)
    async with busy_when_looked_at(monkeypatch, 0.1) as looks:
        tools, said = await _turn(ctx)
    assert len(looks) > 1
    assert MAIN in said
    assert MAY_BE_MORE not in said
    assert tools == {TOOL}


async def test_the_folders_told_are_the_ones_the_tools_were_listed_from(
    project: LocalRig, monkeypatch: pytest.MonkeyPatch, asked: list[Any]
) -> None:
    """兩個工具和名單只問一次：列完工具才開始忙，也不會少."""
    ctx, request = await _started(project, monkeypatch), _request()
    await ToolLayer().process(request, ctx)
    async with busy_database():
        await LocalFoldersLayer().process(request, ctx)
    tools, said = _seen(request)
    assert tools == {TOOL}
    assert MAIN in said
    assert asked == [ASKER]


async def test_the_others_go_on_while_it_waits(
    project: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    beats: list[int] = []

    async def beat() -> None:
        while True:
            await asyncio.sleep(TICK)
            beats.append(len(looks))

    ctx = await _started(project, monkeypatch)
    async with busy_when_looked_at(monkeypatch, 0.1) as looks:
        beating = asyncio.create_task(beat())
        tools, _said = await _turn(ctx)
        beating.cancel()
    assert tools == {TOOL}
    assert beats.count(1) >= 3  # 第一次碰到鎖之後、再問之前


async def test_while_it_stays_busy_it_waits_once_and_using_it_is_refused(
    project: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """照舊列出，執行時再查：查不到、查到不可以都不做."""
    await change(NOT_THE_PROJECTS)
    ctx = await _started(project, monkeypatch)
    assert sum(ASK_AGAIN_SECONDS) < 1.5
    monkeypatch.setattr(gate_module, "ASK_AGAIN_SECONDS", (0.02, 0.04, 0.08))
    async with busy_when_looked_at(monkeypatch, 60) as looks:
        tools, said = await _turn(ctx)
        assert tools == {FILES, TOOL}
        assert MAY_BE_MORE in said
        assert len(looks) == 1 + len(ASK_AGAIN_SECONDS)  # 兩個工具和名單加起來只等一輪
        assert await _use(project) == {"folder_unclear"}
    assert await _use(project) == {"folder_not_chosen"}


async def test_what_was_listed_is_not_used_when_it_runs(
    project: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = await _started(project, monkeypatch)
    assert MAIN in (await _turn(ctx))[1]
    await change(NOT_THE_PROJECTS)
    project.ctx[LOCAL_BASIS_KEY] = ctx[LOCAL_BASIS_KEY]  # 執行時拿到的是同一個 ctx
    assert await _use(project) == {"folder_not_chosen"}


async def test_the_list_to_approve_asks_again(
    project: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """搬移與刪除的清單給人看之前也重新問：不能用了就連預覽都不做."""
    report = folder_report(FOLDER, executable=False).model_copy(update={"revision": 2})
    project.bridge.accept_report(1, report)
    ctx = await _started(project, monkeypatch)
    assert (await _turn(ctx))[0] == {FILES}
    await change(NOT_THE_PROJECTS)
    project.ctx[LOCAL_BASIS_KEY] = ctx[LOCAL_BASIS_KEY]
    items = [{"op": "delete", "path": f"{FOLDER}/a.txt"}]
    args = {"action": "propose", "items": items, "reason": "tidy"}
    preview = await previews_module.tool_preview(
        FILES, args, project.ctx, request_model=SOUL.agent_id, builtin=True
    )
    assert preview is None


async def test_someone_else_does_not_hear_the_names(
    project: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = await _started(project, monkeypatch)
    ctx[LOCAL_BASIS_KEY] = Basis(frozenset(), (folder_key(PLACE),), None, unsure=False)  # 上一輪的
    ctx["human_principal_id"] = "someone-else"
    assert FOLDER not in (await _turn(ctx))[1]
    assert ctx[LOCAL_BASIS_KEY] is None


@pytest.mark.parametrize(
    "kind",
    [
        {"heartbeat_run": True},
        {"resumable_stream": False},
        {"subagent_run": True},
        {"incognito": True},
        {"sns_source": True, "human_principal_id": None, LOCAL_TALK_KEY: None},
    ],
    ids=lambda kind: next(iter(kind)),
)
async def test_other_kinds_of_turns_never_ask_or_wait(
    project: LocalRig, monkeypatch: pytest.MonkeyPatch, asked: list[Any], kind: dict[str, Any]
) -> None:
    ctx = await _started(project, monkeypatch)
    for key, value in kind.items():
        ctx[key] = value
    async with busy_database():
        tools, said = await _turn(ctx)
    assert (tools, asked, FOLDER in said) == (set(), [], False)


@pytest.mark.parametrize("why", ["helper_off", "unpaired", "shared_soul", "incognito_message"])
async def test_nothing_is_asked_when_the_answer_does_not_matter(
    project: LocalRig, monkeypatch: pytest.MonkeyPatch, asked: list[Any], why: str
) -> None:
    ctx = await _started(project, monkeypatch)
    if why == "helper_off":
        monkeypatch.setattr("src.services.local_bridge.ONLINE_WINDOW_SECONDS", -1.0)
    if why == "unpaired":  # 剛解除，小幫手幾秒前還連著
        await project.wiring["get_local_pairing_store"]().revoke()
    if why == "shared_soul":
        for module in (layer_module, execution_module):
            monkeypatch.setattr(module, "has_another_owner", lambda *_who: True)
    async with busy_database():
        tools, _said = await _turn(ctx, incognito=why == "incognito_message")
    assert (tools, asked) == (set(), [])


async def test_a_soul_without_these_tools_does_not_wait(
    project: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = await _started(project, monkeypatch)
    ctx["desired_tools"] = ["read"]
    async with busy_when_looked_at(monkeypatch, 60) as looks:
        tools, said = await _turn(ctx)
    assert (tools, FOLDER in said) == (set(), False)
    assert len(looks) == 2  # 兩個工具各看一次，沒有再問
