"""子代理看得見（chat-readability A2 PR B，ADR-0342）。

登記表多記工具編號、目標（前 200 字）與是不是無痕對話；派出時在子代理的統計資料夾寫
``subagent.json``（無痕只寫派它的靈魂與時間）。目標只給畫面：不進下一輪的 ``<continuity>``，
也不進審查員（禁令 64）。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import threading
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from src.models.identity import AgentIdentity
from src.models.subagent_origin import ORIGIN_FILE, ORIGIN_GOAL_CHARS
from src.services import auto_reviewer
from src.services import dispatch_callback_store as dcs
from src.services.continuity_service import running_subagents_line
from src.services.dispatch_callback_store import get_callback_store
from src.services.hooks.stopping import stop_baseline
from src.services.resource_manager import resource_manager
from src.services.rhythm_service import rhythm_service
from src.services.subagent_registry import GOAL_KEEP_CHARS, RunningSubagent, subagent_registry
from src.tools import subagent_tools as st
from src.utils.time_utils import get_current_epoch, get_current_epoch_ms

_SOUL = AgentIdentity.for_role("Sumi", "Owner", capabilities=["*"])
_HUMAN = AgentIdentity.for_role("user-a", "normal", is_human=True, owned_agents=["Sumi"])
_WAIT_S = 10.0


class _Seen:
    """假的子代理：記下跑的時候登記表裡有什麼、用的是哪個身分，然後直接交回一段字。"""

    def __init__(self) -> None:
        self.running: list[RunningSubagent] = []
        self.identities: list[AgentIdentity] = []


@pytest.fixture
def seen(monkeypatch) -> _Seen:
    record = _Seen()

    async def _fake_run(**kwargs: Any) -> str:
        record.identities.append(kwargs["sub_identity"])
        session_id = kwargs["base_ctx"].get("session_id")
        record.running = subagent_registry.running_in("Sumi", session_id)
        return "做完了"

    monkeypatch.setattr(st, "_assemble_and_run", _fake_run)
    monkeypatch.setattr(st, "session_project_id", AsyncMock(return_value=None))
    monkeypatch.setattr(st, "stop_agent_commands", AsyncMock(return_value=0))
    dcs._reset_callback_store()
    return record


def _ctx(session_id: str, **extra: Any) -> dict[str, Any]:
    rhythm_service.clear_interrupt(session_id)
    return {"session_id": session_id, **stop_baseline(session_id), **extra}


async def _background(goal: str, ctx: dict[str, Any], **kwargs: Any) -> None:
    res = await st.dispatch_subagent(
        goal=goal, identity=_SOUL, request_id="r", _ctx=ctx, **kwargs
    )  # fmt: skip
    token = json.loads(res)["callback_token"]
    assert (await get_callback_store().wait_for_result(token, timeout=_WAIT_S))["status"]


def _origin(identity: AgentIdentity) -> dict[str, Any]:
    path = Path(resource_manager.get_stats_path(identity)) / ORIGIN_FILE
    return json.loads(path.read_text(encoding="utf-8"))


async def test_a_background_subagent_is_listed_with_its_call_id_and_goal(seen, zone_data_root):
    goal = "看一下 a.py " * 40
    await _background(goal, _ctx("s-vis-bg"), task_id="look-1", _call_id="call_9")
    (entry,) = seen.running
    assert (entry.label, entry.call_id, entry.incognito) == ("look-1", "call_9", False)
    assert entry.goal == goal[:GOAL_KEEP_CHARS]


async def test_an_incognito_subagent_is_marked(seen, zone_data_root):
    ctx = _ctx("s-vis-inc", incognito=True, ui_requester=_HUMAN)
    await _background("g", ctx, _call_id="call_1")
    (entry,) = seen.running
    assert entry.incognito is True
    assert entry.requester == _HUMAN


async def test_a_number_as_task_id_still_runs(seen, zone_data_root):
    """模型把代號填成數字：照樣派出，登記表與統計檔都寫成文字."""
    await _background("g", _ctx("s-vis-num"), task_id=7, _call_id="call_4")
    (entry,) = seen.running
    assert entry.label == "7"
    assert _origin(seen.identities[0])["label"] == "7"


async def test_a_blank_task_id_counts_as_unnamed(seen, zone_data_root):
    """只有空白的代號和沒給一樣（卡片也這樣寫）；前後空白拿掉."""
    await _background("g", _ctx("s-vis-blank"), task_id="   ", _call_id="call_7")
    assert seen.running[0].label == "subagent"
    await _background("g", _ctx("s-vis-trim"), task_id=" docs ", _call_id="call_8")
    assert seen.running[0].label == "docs"


async def test_a_blank_task_id_in_a_group_gets_its_number(seen, zone_data_root, monkeypatch):
    found: list[str] = []

    async def _fake_run(**kwargs: Any) -> str:
        found.extend(e.label for e in subagent_registry.running_in("Sumi", "s-vis-grp-blank"))
        return "做完了"

    monkeypatch.setattr(st, "_assemble_and_run", _fake_run)
    await st.dispatch_subagent_group(
        subtasks=[{"goal": "a", "task_id": "  "}, {"goal": "b", "task_id": 2}],
        identity=_SOUL, request_id="r", _ctx=_ctx("s-vis-grp-blank"), _call_id="call_g2",
    )  # fmt: skip
    assert set(found) == {"sub1", "2"}


async def test_waiting_for_it_also_records_the_call_id(seen, zone_data_root):
    await st._dispatch_and_wait(
        goal="g", identity=_SOUL, request_id="r", base_ctx=_ctx("s-vis-sync"), model=None,
        task_id=None, read_only=False, call_id="call_s",
    )  # fmt: skip
    (entry,) = seen.running
    assert entry.call_id == "call_s"


async def test_cancelled_while_writing_the_origin_still_leaves_the_registry(
    seen, zone_data_root, monkeypatch
):
    started, release = threading.Event(), threading.Event()

    def _slow(*_a: Any, **_kw: Any) -> None:
        started.set()
        release.wait(_WAIT_S)

    monkeypatch.setattr(st, "_note_origin", _slow)
    task = asyncio.create_task(st._run_subagent(
        goal="g", parent_identity=_SOUL, parent_request_id="r", base_ctx=_ctx("s-vis-cancel"),
        model="m", call_id="call_c",
    ))  # fmt: skip
    try:
        assert await asyncio.to_thread(started.wait, _WAIT_S)
        running = subagent_registry.running_in("Sumi", "s-vis-cancel")
        assert [entry.call_id for entry in running] == ["call_c"]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
    assert subagent_registry.running_in("Sumi", "s-vis-cancel") == []


async def test_each_subagent_in_a_group_has_its_own_call_id(seen, zone_data_root, monkeypatch):
    found: list[str | None] = []

    async def _fake_run(**kwargs: Any) -> str:
        found.extend(e.call_id for e in subagent_registry.running_in("Sumi", "s-vis-grp"))
        return "做完了"

    monkeypatch.setattr(st, "_assemble_and_run", _fake_run)
    await st.dispatch_subagent_group(
        subtasks=[{"goal": "a"}, {"goal": "b", "task_id": "two"}],
        identity=_SOUL, request_id="r", _ctx=_ctx("s-vis-grp"), _call_id="call_g",
    )  # fmt: skip
    assert set(found) == {"call_g#1", "call_g#2"}


async def test_the_stats_folder_says_who_sent_it_and_why(seen, zone_data_root):
    goal = "整理 docs 資料夾，" * 30
    before = get_current_epoch_ms()
    await _background(goal, _ctx("s-vis-origin"), task_id="docs", _call_id="call_2")
    origin = _origin(seen.identities[0])
    assert origin.pop("started_at") >= before
    assert origin == {"parent_agent_id": "Sumi", "label": "docs", "goal": goal[:ORIGIN_GOAL_CHARS]}


async def test_an_incognito_subagent_leaves_only_who_and_when(seen, zone_data_root):
    await _background("秘密的目標", _ctx("s-vis-origin-inc", incognito=True), task_id="secret")
    origin = _origin(seen.identities[0])
    assert set(origin) == {"parent_agent_id", "started_at", "incognito"}
    assert origin["incognito"] is True
    assert "秘密" not in json.dumps(origin, ensure_ascii=False)


async def test_a_failed_origin_write_does_not_stop_the_subagent(seen, zone_data_root, monkeypatch):
    def _boom(*_a: Any, **_kw: Any) -> None:
        msg = "disk full"
        raise OSError(msg)

    monkeypatch.setattr(resource_manager, "write_json", _boom)
    await _background("g", _ctx("s-vis-origin-fail"), _call_id="call_3")
    assert len(seen.running) == 1


async def test_a_bad_origin_record_does_not_stop_the_subagent(seen, zone_data_root, monkeypatch):
    def _bad(**_kw: Any) -> None:
        msg = "bad origin"
        raise ValueError(msg)

    monkeypatch.setattr(st, "SubagentOrigin", _bad)
    await _background("g", _ctx("s-vis-origin-bad"), _call_id="call_5")
    assert len(seen.running) == 1


def test_the_goal_does_not_reach_the_continuity_block():
    entry = RunningSubagent(
        "look-1", "Sumi", "s-vis-cont", get_current_epoch() - 5,
        call_id="call_1", goal="SECRET-GOAL-TEXT", incognito=False,
    )  # fmt: skip
    key = subagent_registry.add(entry)
    try:
        line = running_subagents_line(_SOUL, "s-vis-cont", get_current_epoch()) or ""
    finally:
        subagent_registry.finish(key)
    assert "look-1" in line
    assert "SECRET-GOAL-TEXT" not in line
    assert "call_1" not in line


def test_the_reviewer_does_not_read_the_registry():
    source = inspect.getsource(auto_reviewer)
    assert "subagent_registry" not in source
    assert "RunningSubagent" not in source
