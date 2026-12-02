"""每段對話一張任務清單（ADR-0343）：存檔第 2 版、讀不懂不寫、上限、刪除、搬移、改名.

同一個代理人的清單都在同一個檔 ``{"format": 2, "boards": {對話編號: 清單}}``；``""`` 是不屬於任何
對話的那張。檔案讀不懂時一律拒絕寫入（一寫就會把所有對話的清單蓋掉）；只有某一張驗不過時，
只影響那一張。

data 根換到 ``zone_data_root``（``tmp_path``），不碰 ``data/``。
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any

import pytest
from memory_server.models.mission import MissionState, TaskStatus
from memory_server.services import mission_manager as mm
from memory_server.services.mission_manager import (
    LegacyImport,
    MissionBookFullError,
    MissionBookUnreadableError,
    MissionManager,
    MissionPersistenceError,
    mission_board_path,
)
from src.models.identity import AgentIdentity
from src.services.review.evidence import has_passing_assertions
from src.tools.mission_tools import mission_tools
from src.utils.session_scope import channel_session_id

if TYPE_CHECKING:
    from pathlib import Path

ALICE = AgentIdentity.for_role(agent_id="Alice", role="Owner")
BOB = AgentIdentity.for_role(agent_id="Bob", role="Owner")
DISPATCH = AgentIdentity.for_role(agent_id="DispatchAgent", role="Base")
SUPERVISOR = AgentIdentity.for_role(
    agent_id="SupervisorAgent", role="Debugger", capabilities=["can_supervise_dispatch"]
)
TASKS = [{"id": "t1", "description": "first"}, {"id": "t2", "description": "second"}]


def _raw_board(
    goal: str = "g", *, status: str = "TODO", updated: float = 1.0, **extra: Any
) -> dict:
    """一張平常存出來的清單（原始 dict）."""
    return {
        "mission_id": "m",
        "goal": goal,
        "agent_id": "Alice",
        "status": status,
        "tasks": [{"id": "t1", "description": "d", "status": status}],
        "metadata": {},
        "created_at": 1.0,
        "updated_at": updated,
        **extra,
    }


def _write(owner: str, text: str) -> Path:
    path = mission_board_path(owner)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _book(owner: str = "Alice") -> dict:
    return json.loads(mission_board_path(owner).read_text(encoding="utf-8"))


async def _start(conversation: str | None, goal: str = "g") -> MissionState:
    return await MissionManager().initialize_mission(
        ALICE, goal, [dict(t) for t in TASKS], conversation=conversation
    )


async def _finish(conversation: str | None) -> None:
    manager = MissionManager()
    for task_id in ("t1", "t2"):
        await manager.update_task(ALICE, task_id, TaskStatus.DOING, conversation=conversation)
        await manager.update_task(ALICE, task_id, TaskStatus.DONE, conversation=conversation)


# --------------------------------------------------------------------------- #
# 1. 每段對話一張
# --------------------------------------------------------------------------- #


async def test_two_conversations_of_one_agent_do_not_touch_each_other(
    zone_data_root: Path,
) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await _start("c1", "goal one")
    await _start("c2", "goal two")
    await manager.update_task(ALICE, "t1", TaskStatus.DOING, conversation="c1")

    one = await manager.get_current_mission(ALICE, conversation="c1")
    two = await manager.get_current_mission(ALICE, conversation="c2")
    assert one is not None and two is not None
    assert (one.goal, one.tasks[0].status) == ("goal one", TaskStatus.DOING)
    assert (two.goal, two.tasks[0].status) == ("goal two", TaskStatus.TODO)
    # 不傳對話是「不屬於任何對話」的那張，和兩段對話分開
    assert await manager.get_current_mission(ALICE) is None
    book = _book()
    assert book["format"] == 2
    assert set(book["boards"]) == {"c1", "c2"}


async def test_a_review_is_recorded_on_the_given_conversations_board(
    zone_data_root: Path,
) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await _start("c1")
    await manager.record_review(
        ALICE, "t1", review_status="REVISING", reviewer_id="critic", conversation="c1"
    )
    book = _book()
    assert set(book["boards"]) == {"c1"}  # 沒有多出 ""
    steps = {task["id"]: task["review_status"] for task in book["boards"]["c1"]["tasks"]}
    assert steps == {"t1": "REVISING", "t2": None}


async def test_no_conversation_is_the_empty_key(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start(None, "plain")
    await _start("", "plain again")
    assert set(_book()["boards"]) == {""}
    state = await MissionManager().get_current_mission(ALICE, conversation="")
    assert state is not None and state.goal == "plain again"


async def test_a_version_1_file_reads_the_same_and_is_written_back_as_version_2(
    zone_data_root: Path,
) -> None:
    _ = zone_data_root
    old = MissionState.model_validate(_raw_board("old goal"))
    _write("Alice", old.model_dump_json(indent=4))

    manager = MissionManager()
    read = await manager.get_current_mission(ALICE)
    assert read is not None
    assert read.model_dump() == old.model_dump()  # 舊呼叫端（不傳對話）行為不變
    assert await manager.get_current_mission(ALICE, conversation="c1") is None

    await _start("c1", "new goal")
    book = _book()
    assert book["format"] == 2
    assert book["boards"][""]["goal"] == "old goal"
    assert book["boards"]["c1"]["goal"] == "new goal"


# --------------------------------------------------------------------------- #
# 2. 讀不懂的檔不寫
# --------------------------------------------------------------------------- #

UNREADABLE = [
    "{not json",
    "[]",
    "null",
    json.dumps({"format": 3, "boards": {}}),
    json.dumps({"format": 2, "boards": []}),
    json.dumps({"format": 2, "boards": {"c1": "not a board"}}),
    json.dumps({"format": 2, "boards": {}, "extra": 1}),
]


def _write_paths(manager: MissionManager) -> list[Any]:
    return [
        lambda: manager.initialize_mission(ALICE, "g", [dict(TASKS[0])], conversation="c1"),
        lambda: manager.update_task(ALICE, "t1", TaskStatus.DOING, conversation="c1"),
        lambda: manager.record_review(
            ALICE, "t1", review_status="REVIEWING", reviewer_id="r", conversation="c1"
        ),
        lambda: manager.finalize_mission(ALICE, "ok", conversation="c1"),
        lambda: manager.save_mission(
            ALICE, MissionState.model_validate(_raw_board()), conversation="c1"
        ),
        lambda: manager.move_conversation_board(ALICE, "c1", "c2"),
        lambda: manager.delete_conversation_board(ALICE, "c1"),
    ]


@pytest.mark.parametrize("content", UNREADABLE)
async def test_an_unreadable_file_is_never_overwritten(zone_data_root: Path, content: str) -> None:
    _ = zone_data_root
    path = _write("Alice", content)
    before = path.read_bytes()
    manager = MissionManager()

    for write in _write_paths(manager):
        with pytest.raises(MissionBookUnreadableError):
            await write()
        assert path.read_bytes() == before

    with pytest.raises(MissionBookUnreadableError):
        await manager.get_current_mission(ALICE, conversation="c1")
    with pytest.raises(MissionBookUnreadableError):
        await manager.list_boards(ALICE)
    assert await manager.has_board(ALICE) is True  # 讀不懂不當成沒有
    assert path.read_bytes() == before


async def test_one_bad_board_only_blocks_itself(zone_data_root: Path) -> None:
    """某一張驗不過：只有那一張的讀寫被拒，另一段對話照常，那一張原樣保留."""
    _ = zone_data_root
    bad = {"goal": 5, "tasks": "x"}
    _write("Alice", json.dumps({"format": 2, "boards": {"c2": bad}}))
    manager = MissionManager()

    await _start("c1", "fine")
    await manager.update_task(ALICE, "t1", TaskStatus.DOING, conversation="c1")
    for write in (
        lambda: manager.initialize_mission(ALICE, "g", [dict(TASKS[0])], conversation="c2"),
        lambda: manager.update_task(ALICE, "t1", TaskStatus.DOING, conversation="c2"),
        lambda: manager.move_conversation_board(ALICE, "c1", "c2"),
    ):
        with pytest.raises(MissionBookUnreadableError):
            await write()
    with pytest.raises(MissionBookUnreadableError):
        await manager.get_current_mission(ALICE, conversation="c2")

    boards = _book()["boards"]
    assert boards["c2"] == bad
    assert boards["c1"]["tasks"][0]["status"] == "DOING"


def test_the_unreadable_error_stands_apart_from_persistence_errors() -> None:
    error = MissionBookUnreadableError()
    assert not isinstance(error, MissionPersistenceError)
    assert not isinstance(error, (OSError, ValueError))
    assert str(error) == MissionBookUnreadableError.MESSAGE
    assert "Alice" not in str(error) and "missions" not in str(error)


async def test_the_tool_answers_with_the_fixed_message(zone_data_root: Path) -> None:
    _ = zone_data_root
    path = _write("Alice", "{not json")
    before = path.read_bytes()
    output = await mission_tools(
        "initialize", identity=ALICE, goal="g", tasks=[{"task_id": "t1", "description": "d"}]
    )
    assert MissionBookUnreadableError.MESSAGE in output
    assert "unknown" not in output  # 不是「結果未知」：確定沒有寫入
    assert path.read_bytes() == before


# --------------------------------------------------------------------------- #
# 3. 存檔上限
# --------------------------------------------------------------------------- #


def test_the_limits_are_named_constants() -> None:
    assert mm.MAX_GOAL_CHARS == 500
    assert mm.MAX_TASK_DESCRIPTION_CHARS == 500
    assert mm.MAX_TASKS_PER_BOARD == 50
    assert mm.MAX_TEST_LOG_HEAD_CHARS == 1000
    assert mm.MAX_TEST_LOG_TAIL_CHARS == 3000
    assert mm.MAX_ARTIFACT_REFS == 50
    assert mm.MAX_BOARDS_PER_AGENT == 200
    assert mm.MAX_BOOK_BYTES == 2 * 1024 * 1024
    assert mm.MAX_CONVERSATION_KEY_CHARS == 128


async def test_long_values_are_clipped_when_written(zone_data_root: Path) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await manager.initialize_mission(ALICE, "G" * 600, [dict(t) for t in TASKS], conversation="c1")
    long_log = "12 passed in 3.2s\n" + "x" * 10_000 + "END-OF-LOG"
    await manager.update_task(ALICE, "t1", TaskStatus.DOING, conversation="c1")
    await manager.update_task(
        ALICE,
        "t1",
        TaskStatus.DOING,
        test_log=long_log,
        artifact_refs=[f"out/{n}.txt" for n in range(60)],
        conversation="c1",
    )
    await manager.update_task(
        ALICE, "t2", TaskStatus.BLOCKED, blocker_detail="B" * 600, conversation="c1"
    )

    state = await manager.get_current_mission(ALICE, conversation="c1")
    assert state is not None
    assert len(state.goal) == mm.MAX_GOAL_CHARS
    stored = state.tasks[0].test_log or ""
    assert stored.startswith(long_log[: mm.MAX_TEST_LOG_HEAD_CHARS])
    assert stored.endswith(long_log[-mm.MAX_TEST_LOG_TAIL_CHARS :])
    assert len(stored) < len(long_log)
    # 互審只看開頭 400 字判斷「N passed」：開頭要留著
    assert has_passing_assertions(stored.strip()[:400])
    assert len(state.tasks[0].artifact_refs) == mm.MAX_ARTIFACT_REFS
    assert len(state.tasks[1].blocker_detail or "") == mm.MAX_TASK_DESCRIPTION_CHARS


async def test_a_short_test_log_is_kept_whole(zone_data_root: Path) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await _start("c1")
    log = "y" * (mm.MAX_TEST_LOG_HEAD_CHARS + mm.MAX_TEST_LOG_TAIL_CHARS)
    await manager.update_task(ALICE, "t1", TaskStatus.DOING, test_log=log, conversation="c1")
    state = await manager.get_current_mission(ALICE, conversation="c1")
    assert state is not None and state.tasks[0].test_log == log


async def test_content_over_the_limits_still_reads_and_other_steps_stay(
    zone_data_root: Path,
) -> None:
    """既有超過的內容照舊讀得到；只截這次傳進來的值，其他步驟（做完的）不動."""
    _ = zone_data_root
    long_log = "z" * 9000
    board = _raw_board("H" * 700, status="TODO")
    board["tasks"] = [
        {"id": "t1", "description": "D" * 800, "status": "DONE", "test_log": long_log},
        {"id": "t2", "description": "d", "status": "TODO"},
    ]
    _write("Alice", json.dumps({"format": 2, "boards": {"c1": board}}))
    manager = MissionManager()

    state = await manager.get_current_mission(ALICE, conversation="c1")
    assert state is not None
    assert len(state.goal) == 700 and state.tasks[0].test_log == long_log

    await manager.update_task(ALICE, "t2", TaskStatus.DOING, conversation="c1")
    after = await manager.get_current_mission(ALICE, conversation="c1")
    assert after is not None
    assert len(after.goal) == 700
    assert after.tasks[0].test_log == long_log
    assert len(after.tasks[0].description) == 800


async def test_too_many_boards_drop_the_oldest_finished_first(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 3)
    boards = {
        "": _raw_board("plain", status="DONE", updated=0.5),  # 最舊、做完，但 "" 不清
        "old-done": _raw_board("old", status="DONE", updated=1.0),
        "new-done": _raw_board("new", status="DONE", updated=5.0),
    }
    _write("Alice", json.dumps({"format": 2, "boards": boards}))

    await _start("c-new")
    assert set(_book()["boards"]) == {"", "new-done", "c-new"}


async def test_too_many_open_boards_refuse_a_new_one(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 2)
    now = mm.get_current_epoch()  # 剛更新過：沒做完、不到 30 天的清單不清（PR 2）
    boards = {"a": _raw_board("a", updated=now), "b": _raw_board("b", status="DOING", updated=now)}
    path = _write("Alice", json.dumps({"format": 2, "boards": boards}))
    before = path.read_bytes()

    with pytest.raises(MissionBookFullError) as raised:
        await _start("c-new")
    assert path.read_bytes() == before
    # 請使用者處理，不叫靈魂去別的對話收（DEV-B 修正）
    assert "Tell the user" in str(raised.value)
    assert "finish or finalize" not in str(raised.value)
    # 已經在的對話照常寫
    await MissionManager().update_task(ALICE, "t1", TaskStatus.DOING, conversation="a")


async def test_a_file_over_the_size_limit_drops_old_finished_boards(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    monkeypatch.setattr(mm, "MAX_BOOK_BYTES", 25_000)
    boards = {
        "": _raw_board("P" * 9000, status="DONE", updated=0.1),
        "old": _raw_board("O" * 9000, status="DONE", updated=1.0),
        "mid": _raw_board("M" * 9000, status="DONE", updated=2.0),
    }
    _write("Alice", json.dumps({"format": 2, "boards": boards}))

    await MissionManager().initialize_mission(
        ALICE, "N" * 400, [{"id": "t1", "description": "x" * 400}], conversation="c-new"
    )
    assert set(_book()["boards"]) == {"", "mid", "c-new"}
    assert mission_board_path("Alice").stat().st_size <= 25_000


async def test_a_file_that_stays_too_big_is_refused(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    monkeypatch.setattr(mm, "MAX_BOOK_BYTES", 20_000)
    now = mm.get_current_epoch()  # 剛更新過：沒做完、不到 30 天的清單不清（PR 2）
    boards = {
        "": _raw_board("P" * 10_000),
        "open": _raw_board("O" * 10_000, status="DOING", updated=now),
    }
    path = _write("Alice", json.dumps({"format": 2, "boards": boards}))
    before = path.read_bytes()
    with pytest.raises(MissionBookFullError):
        await MissionManager().initialize_mission(
            ALICE, "N" * 400, [{"id": "t1", "description": "x" * 400}], conversation="c-new"
        )
    assert path.read_bytes() == before


# --------------------------------------------------------------------------- #
# 4. 對話編號
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("bad", ["x" * 129, "a\nb", "a\x00b", "tab\there"])
async def test_a_bad_conversation_key_is_a_programming_error(
    zone_data_root: Path, bad: str
) -> None:
    _ = zone_data_root
    with pytest.raises(ValueError, match="conversation"):
        await _start(bad)
    assert not mission_board_path("Alice").exists()


async def test_the_longest_key_and_the_real_formats_are_accepted(zone_data_root: Path) -> None:
    _ = zone_data_root
    keys = [
        "k" * mm.MAX_CONVERSATION_KEY_CHARS,
        "session-1764570000000",  # 網頁新對話
        channel_session_id("heartbeat", "Alice"),  # 排程頻道（完整雜湊）
        "home_Alice_1a2b3c4d",  # 排程建的家
    ]
    for key in keys:
        assert mm.is_valid_conversation_key(key)
        await _start(key)
    assert set(_book()["boards"]) == set(keys)


# --------------------------------------------------------------------------- #
# 5. 刪除、搬移、列出
# --------------------------------------------------------------------------- #


async def test_deleting_one_board_keeps_the_others_and_the_last_one_takes_the_file(
    zone_data_root: Path,
) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await _start("c1")
    await _start("c2")
    assert await manager.delete_conversation_board(ALICE, "c1") is True
    assert await manager.delete_conversation_board(ALICE, "c1") is False
    assert set(_book()["boards"]) == {"c2"}
    assert await manager.delete_conversation_board(ALICE, "c2") is True
    assert not mission_board_path("Alice").exists()
    assert await manager.has_board(ALICE) is False


async def test_moving_to_a_conversation_without_a_board(zone_data_root: Path) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await _start("old", "carry me")
    assert await manager.move_conversation_board(ALICE, "old", "new") is True
    assert set(_book()["boards"]) == {"new"}
    moved = await manager.get_current_mission(ALICE, conversation="new")
    assert moved is not None and moved.goal == "carry me"


async def test_moving_over_a_finished_board(zone_data_root: Path) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await _start("new", "finished one")
    await _finish("new")
    await _start("old", "carry me")
    assert await manager.move_conversation_board(ALICE, "old", "new") is True
    moved = await manager.get_current_mission(ALICE, conversation="new")
    assert moved is not None and moved.goal == "carry me"
    assert set(_book()["boards"]) == {"new"}


async def test_an_open_board_at_the_target_is_not_replaced(zone_data_root: Path) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await _start("new", "still open")
    await _start("old", "carry me")
    assert await manager.move_conversation_board(ALICE, "old", "new") is False
    boards = _book()["boards"]
    assert boards["new"]["goal"] == "still open"
    assert boards["old"]["goal"] == "carry me"


async def test_a_finished_or_missing_source_is_not_moved(zone_data_root: Path) -> None:
    _ = zone_data_root
    manager = MissionManager()
    assert await manager.move_conversation_board(ALICE, "nowhere", "new") is False
    await _start("old", "done already")
    await _finish("old")
    assert await manager.move_conversation_board(ALICE, "old", "new") is False
    assert set(_book()["boards"]) == {"old"}


async def test_an_accepted_board_at_the_target_counts_as_finished(zone_data_root: Path) -> None:
    """已驗收（``final_verdict``）就算做完，即使步驟狀態看起來還沒完."""
    _ = zone_data_root
    _write(
        "Alice",
        json.dumps(
            {
                "format": 2,
                "boards": {
                    "new": _raw_board("accepted", final_verdict="ok"),
                    "old": _raw_board("carry me"),
                },
            }
        ),
    )
    assert await MissionManager().move_conversation_board(ALICE, "old", "new") is True
    assert _book()["boards"]["new"]["goal"] == "carry me"


async def test_moving_onto_the_same_conversation_does_nothing(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("c1", "stay")
    assert await MissionManager().move_conversation_board(ALICE, "c1", "c1") is False
    assert _book()["boards"]["c1"]["goal"] == "stay"


async def test_a_board_without_steps_counts_as_open(zone_data_root: Path) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await manager.initialize_mission(ALICE, "todo later", [], conversation="old")
    assert await manager.move_conversation_board(ALICE, "old", "new") is True


async def test_listing_boards_and_keys(zone_data_root: Path) -> None:
    _ = zone_data_root
    manager = MissionManager()
    assert await manager.list_boards(ALICE) == {}
    assert await manager.conversation_keys(ALICE) == []
    await _start(None, "plain")
    await _start("c1", "one")
    boards = await manager.list_boards(ALICE)
    assert {key: board["goal"] for key, board in boards.items()} == {"": "plain", "c1": "one"}
    assert await manager.conversation_keys(ALICE) == ["", "c1"]


# --------------------------------------------------------------------------- #
# 6. 整檔操作：改名、has_board、舊看板搬家
# --------------------------------------------------------------------------- #


async def test_renaming_rewrites_every_readable_board(zone_data_root: Path) -> None:
    _ = zone_data_root
    bad = {"goal": 5}
    await _start("c1")
    await _start(None)
    book = _book()
    book["boards"]["c2"] = bad
    _write("Alice", json.dumps(book))

    assert await MissionManager().move_board(ALICE, BOB) is True
    assert not mission_board_path("Alice").exists()
    boards = _book("Bob")["boards"]
    assert boards["c1"]["agent_id"] == "Bob"
    assert boards[""]["agent_id"] == "Bob"
    assert boards["c2"] == bad  # 讀不懂的那一張原樣保留


async def test_has_board_looks_inside_the_file(zone_data_root: Path) -> None:
    _ = zone_data_root
    manager = MissionManager()
    _write("Alice", json.dumps({"format": 2, "boards": {}}))
    assert await manager.has_board(ALICE) is False
    await _start("c1")
    assert await manager.has_board(ALICE) is True


async def test_old_boards_move_into_the_no_conversation_slot(zone_data_root: Path) -> None:
    legacy = zone_data_root / "personal_drive" / "Alice" / "missions"
    legacy.mkdir(parents=True)
    old = MissionState.model_validate(_raw_board("legacy goal"))
    (legacy / "current_mission.json").write_text(old.model_dump_json(indent=4), encoding="utf-8")

    assert await MissionManager().import_legacy_board(ALICE) is LegacyImport.IMPORTED
    book = _book()
    assert book["format"] == 2
    assert book["boards"][""]["goal"] == "legacy goal"


# --------------------------------------------------------------------------- #
# 7. 外部派工一律用 ""、鎖照樣串行
# --------------------------------------------------------------------------- #


async def test_the_dispatch_board_always_uses_the_empty_key(zone_data_root: Path) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await manager.initialize_mission(
        SUPERVISOR, "first", [dict(TASKS[0])], target_agent_id="DispatchAgent", conversation="c1"
    )
    await manager.update_task(
        SUPERVISOR, "t1", TaskStatus.DOING, target_agent_id="DispatchAgent", conversation="c1"
    )
    # ToukaDispatch 用自己的身分、不帶 target：照舊整張覆蓋（做到一半也一樣）
    await manager.initialize_mission(DISPATCH, "second", [dict(TASKS[1])], conversation="c9")
    book = _book("DispatchAgent")
    assert set(book["boards"]) == {""}
    assert book["boards"][""]["goal"] == "second"
    state = await manager.get_current_mission(
        SUPERVISOR, target_agent_id="DispatchAgent", conversation="c1"
    )
    assert state is not None and state.goal == "second"


async def test_updates_in_two_conversations_are_serialized(zone_data_root: Path) -> None:
    _ = zone_data_root
    manager = MissionManager()
    await _start("c1")
    await _start("c2")
    await asyncio.gather(
        manager.update_task(ALICE, "t1", TaskStatus.DOING, conversation="c1"),
        manager.update_task(ALICE, "t1", TaskStatus.BLOCKED, blocker_detail="x", conversation="c2"),
        manager.update_task(ALICE, "t2", TaskStatus.DOING, conversation="c1"),
    )
    boards = _book()["boards"]
    assert [t["status"] for t in boards["c1"]["tasks"]] == ["DOING", "DOING"]
    assert boards["c2"]["tasks"][0]["status"] == "BLOCKED"
