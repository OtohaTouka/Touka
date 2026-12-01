"""清單檔放不下時清哪幾張（ADR-0340 PR 2；PR 1 審查留下的第 3、6 項）.

- 存檔改緊湊格式；整個檔只序列化一次，大小用每張加總（緊湊格式下加總就是整個檔的大小）。
- 放不下時先清最舊的已做完清單；還不夠再清超過 30 天沒更新、沒做完的（最舊先）；``""`` 與這次
  寫的那張永遠不清；不主動清。
- 清掉其他對話沒做完的清單時，工具結果寫明張數、請靈魂告訴使用者（ADR-0078 失效不沉默）；只清
  已做完的清單不寫。

data 根換到 ``zone_data_root``（``tmp_path``），不碰 ``data/``；沒有模型呼叫。
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from memory_server.services import mission_manager as mm
from memory_server.services.mission_manager import (
    MissionBookFullError,
    MissionManager,
    mission_board_path,
)
from src.models.identity import AgentIdentity
from src.tools import mission_tools as mt
from src.tools.mission_tools import ActionOutcome, MissionCall, mission_tools

if TYPE_CHECKING:
    from pathlib import Path

ALICE = AgentIdentity.for_role(agent_id="Alice", role="Owner")
NOW = 2_000_000_000.0
TASKS = [{"task_id": "t1", "description": "x"}]
DAY = 24 * 3600


def _board(*, status: str, updated: float, goal: str = "g") -> dict[str, Any]:
    return {
        "mission_id": "m",
        "goal": goal,
        "agent_id": "Alice",
        "status": status,
        "tasks": [{"id": "t1", "description": "d", "status": status}],
        "metadata": {},
        "created_at": updated,
        "updated_at": updated,
    }


def _open(updated: float) -> dict[str, Any]:
    return _board(status="TODO", updated=updated)


def _done(updated: float) -> dict[str, Any]:
    return _board(status="DONE", updated=updated)


def _write_book(boards: dict[str, Any], *, indent: int | None = None) -> Path:
    path = mission_board_path("Alice")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"format": 2, "boards": boards}, ensure_ascii=False, indent=indent),
        encoding="utf-8",
    )
    return path


def _keys() -> set[str]:
    return set(json.loads(mission_board_path("Alice").read_text(encoding="utf-8"))["boards"])


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mm, "get_current_epoch", lambda: NOW)


# --------------------------------------------------------------------------- #
# 1. 常數與緊湊格式
# --------------------------------------------------------------------------- #


def test_idle_lists_mean_thirty_days_without_an_update() -> None:
    assert mm.STALE_OPEN_BOARD_DAYS == 30
    assert mm.STALE_OPEN_BOARD_SECONDS == 30 * DAY


async def test_the_book_is_stored_compact(zone_data_root: Path) -> None:
    _ = zone_data_root
    await MissionManager().initialize_mission(
        ALICE, "目標", [{"id": "t1", "description": "第一步"}], conversation="c1"
    )
    text = mission_board_path("Alice").read_text(encoding="utf-8")
    assert "\n" not in text
    assert text == json.dumps(json.loads(text), ensure_ascii=False, separators=(",", ":"))
    assert "目標" in text  # 中文照原字存（不跳脫）


async def test_an_indented_book_from_before_still_reads_and_is_rewritten_compact(
    zone_data_root: Path,
) -> None:
    _ = zone_data_root
    _write_book({"c1": _open(1.0)}, indent=4)
    manager = MissionManager()
    state = await manager.get_current_mission(ALICE, conversation="c1")
    assert state is not None and state.tasks[0].id == "t1"
    await manager.update_task(ALICE, "t1", mm.TaskStatus.DOING, conversation="c1")
    assert "\n" not in mission_board_path("Alice").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- #
# 2. 只序列化一次、大小用加總（純函式）
# --------------------------------------------------------------------------- #


def test_the_summed_size_is_the_exact_file_size(
    monkeypatch: pytest.MonkeyPatch, frozen: None
) -> None:
    _ = frozen
    boards = {
        "": _open(1.0),
        "keep": _open(NOW),
        "old": _done(10.0),
        "newer": _done(20.0),
        "中文": _done(30.0),
    }
    without_old = {k: v for k, v in boards.items() if k != "old"}
    exact = len(mm._encode_book(without_old).encode("utf-8"))

    monkeypatch.setattr(mm, "MAX_BOOK_BYTES", exact)
    text, cleared = mm._fit_book(dict(boards), "keep")
    assert set(json.loads(text)["boards"]) == set(without_old)  # 剛好放得下：只清最舊那張
    assert len(text.encode("utf-8")) == exact
    assert cleared == 0

    monkeypatch.setattr(mm, "MAX_BOOK_BYTES", exact - 1)
    text, _ = mm._fit_book(dict(boards), "keep")
    assert set(json.loads(text)["boards"]) == {"", "keep", "中文"}  # 再多清一張


def test_fitting_encodes_the_whole_book_once(
    monkeypatch: pytest.MonkeyPatch, frozen: None
) -> None:
    _ = frozen
    calls: list[int] = []
    real = mm._encode_book

    def counting(boards: dict[str, Any]) -> str:
        calls.append(len(boards))
        return real(boards)

    monkeypatch.setattr(mm, "_encode_book", counting)
    monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 2)
    boards = {"keep": _open(NOW), **{f"d{i}": _done(float(i)) for i in range(6)}}
    text, _ = mm._fit_book(boards, "keep")
    assert calls == [2]
    assert set(json.loads(text)["boards"]) == {"keep", "d5"}


# --------------------------------------------------------------------------- #
# 3. 清的順序
# --------------------------------------------------------------------------- #


def test_finished_lists_go_first_then_idle_unfinished_ones_oldest_first(
    monkeypatch: pytest.MonkeyPatch, frozen: None
) -> None:
    _ = frozen
    boards = {
        "": _open(1.0),  # 不屬於任何對話：不清
        "keep": _open(NOW),  # 這次寫的：不清
        "done_recent": _done(NOW - DAY),
        "idle_31": _open(NOW - 31 * DAY),
        "idle_40": _open(NOW - 40 * DAY),
        "busy": _open(NOW - 29 * DAY),  # 還不到 30 天：不清
    }
    monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 4)
    text, cleared = mm._fit_book(dict(boards), "keep")
    assert set(json.loads(text)["boards"]) == {"", "keep", "idle_31", "busy"}
    assert cleared == 1  # 已做完的先清，還差一張才清最舊的那張沒做完的

    monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 3)
    text, cleared = mm._fit_book(dict(boards), "keep")
    assert set(json.loads(text)["boards"]) == {"", "keep", "busy"}
    assert cleared == 2


def test_recent_empty_and_current_lists_are_never_cleared(
    monkeypatch: pytest.MonkeyPatch, frozen: None
) -> None:
    """``""``、這次寫的那張即使很久沒動也不清；不到 30 天的沒做完清單也不清：放不下就拒絕."""
    _ = frozen
    boards = {"": _open(1.0), "keep": _open(1.0), "busy": _open(NOW - 29 * DAY)}
    monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 2)
    with pytest.raises(MissionBookFullError):
        mm._fit_book(dict(boards), "keep")


@pytest.mark.parametrize(
    "broken",
    [
        {**_done(1.0), "tasks": [{"id": "t1", "description": "d", "status": "WEIRD"}]},
        {key: value for key, value in _done(1.0).items() if key != "mission_id"},
        "not a board",
    ],
)
def test_a_list_that_cannot_be_read_is_never_cleared(
    monkeypatch: pytest.MonkeyPatch, frozen: None, broken: Any
) -> None:
    """驗不過的那一張不清：不認得的狀態、缺欄位不能當成做完或很久沒動（清了不計數、回不來）."""
    _ = frozen
    boards = {"keep": _open(NOW), "broken": broken, "done": _done(5.0)}
    assert mm._spare_boards(boards, "keep") == ["done"]
    monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 1)
    with pytest.raises(MissionBookFullError):
        mm._fit_book(dict(boards), "keep")


async def test_nothing_is_cleared_while_there_is_room(
    zone_data_root: Path, frozen: None
) -> None:
    """不主動清：放得下時，很久沒動的清單照樣留著."""
    _ = (zone_data_root, frozen)
    _write_book({"idle": _open(1.0), "done": _done(1.0)})
    manager = MissionManager()
    await manager.initialize_mission(
        ALICE, "g", [{"id": "t1", "description": "x"}], conversation="c1"
    )
    assert _keys() == {"idle", "done", "c1"}
    assert manager.idle_lists_cleared == 0


# --------------------------------------------------------------------------- #
# 4. 看得見：log 與工具結果
# --------------------------------------------------------------------------- #


async def test_a_write_that_clears_idle_lists_counts_and_logs_them(
    zone_data_root: Path,
    frozen: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _ = (zone_data_root, frozen)
    _write_book({"idle_a": _open(1.0), "idle_b": _open(2.0), "done": _done(3.0)})
    monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 1)
    manager = MissionManager()
    with caplog.at_level(logging.WARNING):
        await manager.initialize_mission(
            ALICE, "SECRET-GOAL", [{"id": "t1", "description": "x"}], conversation="c1"
        )
    assert _keys() == {"c1"}
    assert manager.idle_lists_cleared == 2
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("Alice" in w and "2" in w for w in warnings), warnings
    assert not any("SECRET-GOAL" in w for w in warnings)  # 不記內容


async def test_a_full_book_counts_nothing(
    zone_data_root: Path, frozen: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = (zone_data_root, frozen)
    _write_book({"busy": _open(NOW)})
    monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 1)
    manager = MissionManager()
    with pytest.raises(MissionBookFullError):
        await manager.initialize_mission(ALICE, "g", [], conversation="c1")
    assert manager.idle_lists_cleared == 0
    assert _keys() == {"busy"}


@pytest.fixture
def on_new(zone_data_root: Path, frozen: None, monkeypatch: pytest.MonkeyPatch) -> None:
    _ = (zone_data_root, frozen)
    monkeypatch.setattr(mt, "board_conversation", AsyncMock(return_value="c-new"))


async def test_the_tool_tells_the_soul_how_many_unfinished_lists_were_cleared(
    on_new: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = on_new
    _write_book({"idle_a": _open(1.0), "idle_b": _open(2.0), "done": _done(3.0)})
    monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 1)
    text = await mission_tools(action="initialize", identity=ALICE, goal="g", tasks=TASKS)
    assert text.startswith("✅ Mission Initialized")
    assert mt.IDLE_LISTS_CLEARED_NOTE.format(count=2) in text
    assert "30 days" in text and "Tell the user" in text


async def test_clearing_only_finished_lists_adds_no_note(
    on_new: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = on_new
    _write_book({"idle": _open(1.0), "done_a": _done(2.0), "done_b": _done(3.0)})
    monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 2)
    text = await mission_tools(action="initialize", identity=ALICE, goal="g", tasks=TASKS)
    assert _keys() == {"idle", "c-new"}
    assert text == "✅ Mission Initialized: 'g' with 1 tasks."


async def test_the_note_keeps_a_structured_result_parseable() -> None:
    manager = MissionManager()
    manager.idle_lists_cleared = 3
    call = MissionCall(
        manager=manager, identity=ALICE, target_agent_id=None, conversation="c1", ctx=None
    )
    payload = json.loads(
        await mt._finish_action(call, ActionOutcome(json.dumps({"error_class": "x"})))
    )
    assert payload["error_class"] == "x"
    assert payload["note"] == mt.IDLE_LISTS_CLEARED_NOTE.format(count=3)
    plain = await mt._finish_action(call, ActionOutcome("done"))
    assert plain == f"done\n{mt.IDLE_LISTS_CLEARED_NOTE.format(count=3)}"


# --------------------------------------------------------------------------- #
# 共用沙盒不留清單（conftest 1b）
# --------------------------------------------------------------------------- #
# pytest-randomly 會打亂順序：兩條做一樣的事（先確認沒有清單、再寫一張），不管誰先跑，
# 第二條都會看到第一條留下的清單，除非 conftest 在兩條之間清掉了共用沙盒的 missions。

LEAK = AgentIdentity.for_role(agent_id="SandboxLeakCheck", role="Owner")


async def _write_on_the_shared_sandbox() -> None:
    assert not mission_board_path(LEAK.agent_id).exists()
    await MissionManager().initialize_mission(LEAK, "g", [{"id": "t1", "description": "x"}])
    assert mission_board_path(LEAK.agent_id).exists()


async def test_a_list_on_the_shared_sandbox_is_gone_before_the_next_test() -> None:
    """做到一半的清單不能整張換新：上一條留下的會擋住下一條在 ``""`` 上建立."""
    await _write_on_the_shared_sandbox()


async def test_the_shared_sandbox_starts_without_lists() -> None:
    """和上一條成對：順序被打亂也一樣，後跑的那條抓得到沒清掉的清單."""
    await _write_on_the_shared_sandbox()
