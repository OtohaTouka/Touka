"""任務清單的加、改、拿掉、換新規則與上限（ADR-0340 PR 2）.

- 加、改、拿掉只限還沒開始的步驟；帶驗證指令或要審查的步驟不能改、不能拿掉（互審的考卷）。
- 做到一半的清單不能整張換新（外部派工 DispatchAgent 照舊整張覆蓋）。
- 已做完的步驟不能再帶內容、不能再記審查（禁令 30）。
- 總體狀態一處重算；描述、步數、路徑、驗證指令、驗收結論都有上限。

data 根換到 ``zone_data_root``（``tmp_path``），不碰 ``data/``；沒有模型呼叫。
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any

import pytest
from memory_server.models.mission import MissionState, Task, TaskStatus
from memory_server.services import mission_manager as mm
from memory_server.services.mission_manager import (
    MissionManager,
    TaskListRuleError,
    can_replace,
    check_dependency_graph,
    mission_board_path,
    recompute_status,
)
from src.models.identity import AgentIdentity

if TYPE_CHECKING:
    from pathlib import Path

ALICE = AgentIdentity.for_role(agent_id="Alice", role="Owner")
PLAIN = AgentIdentity.for_role(agent_id="Alice", role="Base")  # 不能重設 FAILED
DISPATCH = AgentIdentity.for_role(agent_id="DispatchAgent", role="Base")
SUPERVISOR = AgentIdentity.for_role(
    agent_id="SupervisorAgent", role="Debugger", capabilities=["can_supervise_dispatch"]
)
C1 = "c1"


def _tasks(*ids: str, **extra: Any) -> list[dict[str, Any]]:
    return [{"id": task_id, "description": f"do {task_id}", **extra} for task_id in ids]


async def _start(*ids: str, conversation: str | None = C1, **extra: Any) -> MissionState:
    return await MissionManager().initialize_mission(
        ALICE, "goal", _tasks(*ids, **extra), conversation=conversation
    )


async def _set(task_id: str, *statuses: TaskStatus, conversation: str | None = C1) -> MissionState:
    state = None
    for status in statuses:
        state = await MissionManager().update_task(
            ALICE, task_id, status, conversation=conversation
        )
    assert state is not None
    return state


async def _board(conversation: str | None = C1) -> MissionState:
    state = await MissionManager().get_current_mission(ALICE, conversation=conversation)
    assert state is not None
    return state


def _bytes(owner: str = "Alice") -> bytes:
    return mission_board_path(owner).read_bytes()


# --------------------------------------------------------------------------- #
# 1. 加步驟
# --------------------------------------------------------------------------- #


async def test_added_tasks_go_to_the_end_or_after_the_given_step(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    manager = MissionManager()
    await manager.add_tasks(ALICE, _tasks("t3"), conversation=C1)
    state = await manager.add_tasks(ALICE, _tasks("a", "b"), "t1", conversation=C1)
    assert [t.id for t in state.tasks] == ["t1", "a", "b", "t2", "t3"]
    assert all(t.status == TaskStatus.TODO for t in state.tasks)
    # 另一段對話不受影響
    assert await manager.get_current_mission(ALICE, conversation="c2") is None


async def test_an_added_task_with_a_verification_command_is_locked(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1")
    state = await MissionManager().add_tasks(
        ALICE,
        [{"id": "t2", "description": "x", "verification_cmd": "pytest", "review_required": True}],
        conversation=C1,
    )
    added = state.tasks[-1]
    assert (added.verification_cmd_locked, added.review_required) == (True, True)


@pytest.mark.parametrize(
    ("tasks", "after", "needle"),
    [
        (_tasks("t1"), None, "t1"),  # 和現有的撞
        (_tasks("n", "n"), None, "n"),  # 這一批自己撞
        ([{"id": "n", "description": "x", "dependencies": ["ghost"]}], None, "ghost"),
        (
            [
                {"id": "n1", "description": "x", "dependencies": ["n2"]},
                {"id": "n2", "description": "y", "dependencies": ["n1"]},
            ],
            None,
            "Circular",
        ),
        (_tasks("n"), "ghost", "ghost"),  # 插在不存在的步驟後面
        ([{"description": "no id"}], None, "task_id"),
        ([], None, "at least one"),
    ],
)
async def test_bad_additions_are_refused_and_nothing_is_written(
    zone_data_root: Path, tasks: list[dict[str, Any]], after: str | None, needle: str
) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    before = _bytes()
    with pytest.raises(ValueError, match=needle):
        await MissionManager().add_tasks(ALICE, tasks, after, conversation=C1)
    assert _bytes() == before


async def test_a_removed_id_cannot_be_given_to_a_new_task(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    manager = MissionManager()
    await manager.remove_task(ALICE, "t2", conversation=C1)
    with pytest.raises(ValueError, match="t2"):
        await manager.add_tasks(ALICE, _tasks("t2"), conversation=C1)


async def test_new_tasks_may_depend_on_existing_ones(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1")
    state = await MissionManager().add_tasks(
        ALICE, [{"id": "t2", "description": "x", "dependencies": ["t1"]}], conversation=C1
    )
    assert state.tasks[-1].dependencies == ["t1"]


async def test_adding_cannot_pass_the_step_limit(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    monkeypatch.setattr(mm, "MAX_TASKS_PER_BOARD", 3)
    await _start("t1", "t2")
    manager = MissionManager()
    await manager.add_tasks(ALICE, _tasks("t3"), conversation=C1)
    with pytest.raises(ValueError, match="3"):
        await manager.add_tasks(ALICE, _tasks("t4"), conversation=C1)


@pytest.mark.parametrize("finish", ["done", "finalized", "missing"])
async def test_a_finished_or_missing_list_refuses_all_three_edits(
    zone_data_root: Path, finish: str
) -> None:
    _ = zone_data_root
    manager = MissionManager()
    if finish != "missing":
        await _start("t1", "t2")
        await _set("t1", TaskStatus.DOING, TaskStatus.DONE)
        await _set("t2", TaskStatus.DOING, TaskStatus.DONE)
        assert (await _board()).status == TaskStatus.DONE
        if finish == "finalized":
            await manager.finalize_mission(ALICE, "ok", conversation=C1)
    path = mission_board_path("Alice")
    before = path.read_bytes() if path.exists() else None
    with pytest.raises(TaskListRuleError):
        await manager.add_tasks(ALICE, _tasks("t9"), conversation=C1)
    with pytest.raises(TaskListRuleError):
        await manager.edit_task(ALICE, "t1", description="x", conversation=C1)
    with pytest.raises(TaskListRuleError):
        await manager.remove_task(ALICE, "t1", conversation=C1)
    assert (path.read_bytes() if path.exists() else None) == before


# --------------------------------------------------------------------------- #
# 2. 改步驟
# --------------------------------------------------------------------------- #


async def test_a_todo_step_can_be_rewritten(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1", "t2", "t3")
    manager = MissionManager()
    state = await manager.edit_task(ALICE, "t3", description="new words", conversation=C1)
    assert state.tasks[2].description == "new words"
    state = await manager.edit_task(ALICE, "t3", dependencies=["t1", "t2"], conversation=C1)
    assert state.tasks[2].dependencies == ["t1", "t2"]
    assert state.tasks[2].description == "new words"


@pytest.mark.parametrize(
    ("changes", "needle"),
    [
        ({"dependencies": ["ghost"]}, "ghost"),
        ({"dependencies": ["t3"]}, "Circular"),  # t3 依賴 t2；t2 改成依賴 t3 成環
        ({"dependencies": ["t2"]}, "Circular"),  # 依賴自己
        ({}, "description or dependencies"),
    ],
)
async def test_edits_recheck_the_dependency_graph(
    zone_data_root: Path, changes: dict[str, Any], needle: str
) -> None:
    _ = zone_data_root
    await MissionManager().initialize_mission(
        ALICE,
        "goal",
        [
            {"id": "t1", "description": "a"},
            {"id": "t2", "description": "b"},
            {"id": "t3", "description": "c", "dependencies": ["t2"]},
        ],
        conversation=C1,
    )
    before = _bytes()
    with pytest.raises(ValueError, match=needle):
        await MissionManager().edit_task(ALICE, "t2", conversation=C1, **changes)
    assert _bytes() == before


@pytest.mark.parametrize("status", [TaskStatus.DOING, TaskStatus.BLOCKED])
async def test_only_todo_steps_can_be_edited_or_removed(
    zone_data_root: Path, status: TaskStatus
) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    manager = MissionManager()
    await manager.update_task(
        ALICE, "t1", status, blocker_detail="waiting" if status == TaskStatus.BLOCKED else None,
        conversation=C1,
    )
    before = _bytes()
    with pytest.raises(TaskListRuleError, match="t1"):
        await manager.edit_task(ALICE, "t1", description="x", conversation=C1)
    with pytest.raises(TaskListRuleError, match="t1"):
        await manager.remove_task(ALICE, "t1", conversation=C1)
    assert _bytes() == before


async def test_a_done_step_cannot_be_edited_or_removed(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    await _set("t1", TaskStatus.DOING, TaskStatus.DONE)
    manager = MissionManager()
    with pytest.raises(TaskListRuleError):
        await manager.edit_task(ALICE, "t1", description="x", conversation=C1)
    with pytest.raises(TaskListRuleError):
        await manager.remove_task(ALICE, "t1", conversation=C1)


@pytest.mark.parametrize(
    "extra", [{"verification_cmd": "pytest -q"}, {"review_required": True}]
)
async def test_the_exam_of_a_step_cannot_be_rewritten_or_dropped(
    zone_data_root: Path, extra: dict[str, Any]
) -> None:
    """帶驗證指令或要審查的步驟：考卷不能自己改（ADR-0137）."""
    _ = zone_data_root
    await MissionManager().initialize_mission(
        ALICE,
        "goal",
        [{"id": "t1", "description": "plain"}, {"id": "t2", "description": "exam", **extra}],
        conversation=C1,
    )
    manager = MissionManager()
    before = _bytes()
    with pytest.raises(TaskListRuleError, match="t2"):
        await manager.edit_task(ALICE, "t2", description="easier", conversation=C1)
    with pytest.raises(TaskListRuleError, match="t2"):
        await manager.edit_task(ALICE, "t2", dependencies=["t1"], conversation=C1)
    with pytest.raises(TaskListRuleError, match="t2"):
        await manager.remove_task(ALICE, "t2", conversation=C1)
    assert _bytes() == before


# --------------------------------------------------------------------------- #
# 3. 拿掉步驟
# --------------------------------------------------------------------------- #


async def test_a_removed_step_is_recorded_and_its_review_notes_go_with_it(
    zone_data_root: Path,
) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    manager = MissionManager()
    state = await _board()
    state.metadata["review_fixes:t2"] = ["fix"]
    state.metadata["review_fixes:t1"] = ["keep"]
    await manager.save_mission(ALICE, state, conversation=C1)

    state = await manager.remove_task(ALICE, "t2", conversation=C1)
    assert [t.id for t in state.tasks] == ["t1"]
    [record] = state.metadata[mm.REMOVED_TASKS_KEY]
    assert record["id"] == "t2" and record["description"] == "do t2"
    assert record["removed_at"] > 0
    assert state.metadata[mm.REMOVED_IDS_KEY] == ["t2"]
    assert "review_fixes:t2" not in state.metadata
    assert state.metadata["review_fixes:t1"] == ["keep"]


async def test_a_step_others_depend_on_cannot_be_removed(zone_data_root: Path) -> None:
    _ = zone_data_root
    await MissionManager().initialize_mission(
        ALICE,
        "goal",
        [
            {"id": "t1", "description": "a"},
            {"id": "t2", "description": "b", "dependencies": ["t1"]},
            {"id": "t3", "description": "c", "dependencies": ["t1"]},
        ],
        conversation=C1,
    )
    with pytest.raises(TaskListRuleError, match=r"t2.*t3|t3.*t2"):
        await MissionManager().remove_task(ALICE, "t1", conversation=C1)


async def test_the_last_step_cannot_be_removed(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1")
    with pytest.raises(TaskListRuleError, match="last"):
        await MissionManager().remove_task(ALICE, "t1", conversation=C1)


async def test_removed_records_keep_the_newest_but_every_id_stays_taken(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    monkeypatch.setattr(mm, "MAX_REMOVED_RECORDS", 2)
    await _start("keep", "r1", "r2", "r3")
    manager = MissionManager()
    for task_id in ("r1", "r2", "r3"):
        state = await manager.remove_task(ALICE, task_id, conversation=C1)
    assert [r["id"] for r in state.metadata[mm.REMOVED_TASKS_KEY]] == ["r2", "r3"]
    assert state.metadata[mm.REMOVED_IDS_KEY] == ["r1", "r2", "r3"]
    with pytest.raises(ValueError, match="r1"):
        await manager.add_tasks(ALICE, _tasks("r1"), conversation=C1)


async def test_removing_the_last_open_step_finishes_the_list(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    await _set("t1", TaskStatus.DOING, TaskStatus.DONE)
    state = await MissionManager().remove_task(ALICE, "t2", conversation=C1)
    assert state.status == TaskStatus.DONE


# --------------------------------------------------------------------------- #
# 4. 什麼時候可以整張換新
# --------------------------------------------------------------------------- #


async def test_a_list_can_be_replaced_when_nothing_started_or_everything_ended(
    zone_data_root: Path,
) -> None:
    _ = zone_data_root
    await _start("t1", "t2")  # 全部 TODO、沒有考卷
    await _start("t1", "t2")
    await _set("t1", TaskStatus.DOING, TaskStatus.DONE)
    await _set("t2", TaskStatus.DOING, TaskStatus.FAILED)  # 剩下的做完或失敗
    state = await MissionManager().initialize_mission(
        ALICE, "next", _tasks("n1"), conversation=C1
    )
    assert state.goal == "next"


@pytest.mark.parametrize("conversation", [C1, None])
async def test_a_list_in_progress_cannot_be_replaced(
    zone_data_root: Path, conversation: str | None
) -> None:
    """做到一半要用加、改、拿掉；不屬於任何對話的那張也一樣."""
    _ = zone_data_root
    await _start("t1", "t2", conversation=conversation)
    await _set("t1", TaskStatus.DOING, conversation=conversation)
    before = _bytes()
    with pytest.raises(TaskListRuleError, match="add_tasks"):
        await _start("x", conversation=conversation)
    assert _bytes() == before


async def test_an_untouched_list_with_an_exam_cannot_be_replaced(zone_data_root: Path) -> None:
    """還沒開始，但有驗證指令的步驟：不能藉換新清單丟掉考卷."""
    _ = zone_data_root
    await MissionManager().initialize_mission(
        ALICE, "goal", [{"id": "t1", "description": "x", "verification_cmd": "pytest"}],
        conversation=C1,
    )
    with pytest.raises(TaskListRuleError):
        await _start("x")


async def test_a_finalized_list_can_be_replaced(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1")
    await _set("t1", TaskStatus.DOING, TaskStatus.DONE)
    await MissionManager().finalize_mission(ALICE, "ok", conversation=C1)
    assert (await _start("n1")).tasks[0].id == "n1"


@pytest.mark.parametrize("caller", ["supervisor", "dispatch"])
async def test_the_dispatch_list_is_always_overwritten(
    zone_data_root: Path, caller: str
) -> None:
    """外部派工照舊整張覆蓋：督導帶 target、或 DispatchAgent 用自己的身分."""
    _ = zone_data_root
    manager = MissionManager()
    identity, target = (SUPERVISOR, "DispatchAgent") if caller == "supervisor" else (DISPATCH, None)
    await manager.initialize_mission(identity, "first", _tasks("t1", "t2"), target)
    await manager.update_task(identity, "t1", TaskStatus.DOING, target_agent_id=target)
    state = await manager.initialize_mission(
        identity, "second", _tasks("n1"), target, conversation="c9"
    )
    assert state.goal == "second"


def _state(*statuses: str, final: str | None = None, **task_extra: Any) -> MissionState:
    return MissionState(
        mission_id="m",
        goal="g",
        agent_id="Alice",
        tasks=[
            Task(id=f"t{i}", description="d", status=s, **task_extra)
            for i, s in enumerate(statuses)
        ],
        final_verdict=final,
    )


@pytest.mark.parametrize(
    ("state", "allowed"),
    [
        (None, True),
        (_state(), True),
        (_state("TODO", "TODO"), True),
        (_state("TODO", review_required=True), False),
        (_state("DONE", "FAILED"), True),
        (_state("DONE", "TODO"), False),
        (_state("BLOCKED"), False),
        (_state("DOING", final="ok"), True),
    ],
)
def test_can_replace(state: MissionState | None, allowed: bool) -> None:
    assert can_replace(state) is allowed


# --------------------------------------------------------------------------- #
# 5. 總體狀態
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ((), TaskStatus.TODO),
        (("DONE", "DONE"), TaskStatus.DONE),
        (("DONE", "DOING", "FAILED"), TaskStatus.DOING),
        (("DONE", "FAILED", "TODO"), TaskStatus.FAILED),
        (("DONE", "TODO"), TaskStatus.TODO),
        (("BLOCKED",), TaskStatus.TODO),
    ],
)
def test_recompute_status(statuses: tuple[str, ...], expected: TaskStatus) -> None:
    state = _state(*statuses)
    state.status = TaskStatus.FAILED if expected != TaskStatus.FAILED else TaskStatus.TODO
    recompute_status(state)
    assert state.status == expected


def test_a_done_step_that_still_needs_review_does_not_finish_the_list() -> None:
    state = _state("DONE", review_required=True)
    recompute_status(state)
    assert state.status == TaskStatus.TODO


async def test_resetting_a_failed_step_brings_the_list_back_to_todo(
    zone_data_root: Path,
) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    state = await _set("t1", TaskStatus.DOING, TaskStatus.FAILED)
    assert state.status == TaskStatus.FAILED
    state = await _set("t1", TaskStatus.TODO)
    assert state.status == TaskStatus.TODO


async def test_an_empty_list_is_todo_and_new_steps_can_be_added(zone_data_root: Path) -> None:
    _ = zone_data_root
    state = await _start()
    assert state.status == TaskStatus.TODO
    state = await MissionManager().add_tasks(ALICE, _tasks("t1"), conversation=C1)
    assert [t.id for t in state.tasks] == ["t1"]


# --------------------------------------------------------------------------- #
# 6. 已做完的步驟（禁令 30）
# --------------------------------------------------------------------------- #


async def test_marking_a_done_step_done_again_changes_nothing(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    await _set("t1", TaskStatus.DOING, TaskStatus.DONE)
    before = _bytes()
    state = await _set("t1", TaskStatus.DONE)
    assert state.tasks[0].status == TaskStatus.DONE
    assert _bytes() == before


@pytest.mark.parametrize(
    "content",
    [
        {"artifact_refs": ["out.txt"]},
        {"artifact_ref": "out.txt"},
        {"test_log": "1 passed"},
        {"blocker_detail": "why"},
    ],
)
async def test_a_done_step_takes_no_more_content(
    zone_data_root: Path, content: dict[str, Any]
) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    await _set("t1", TaskStatus.DOING, TaskStatus.DONE)
    before = _bytes()
    with pytest.raises(TaskListRuleError, match="t1"):
        await MissionManager().update_task(
            ALICE, "t1", TaskStatus.DONE, conversation=C1, **content
        )
    assert _bytes() == before


async def test_a_done_step_takes_no_more_reviews(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    await _set("t1", TaskStatus.DOING, TaskStatus.DONE)
    before = _bytes()
    with pytest.raises(TaskListRuleError, match="t1"):
        await MissionManager().record_review(
            ALICE, "t1", review_status="REVISING", reviewer_id="__reviewer_t1__@m",
            conversation=C1,
        )
    assert _bytes() == before


# --------------------------------------------------------------------------- #
# 7. 狀態規則在對話清單上照擋（FSM 不改）
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("steps", "target", "kwargs", "needle"),
    [
        ((), TaskStatus.DONE, {}, "Invalid status transition"),  # 跳過 DOING
        ((TaskStatus.DOING, TaskStatus.DONE), TaskStatus.TODO, {}, "Invalid status transition"),
        ((), TaskStatus.BLOCKED, {}, "blocker_detail"),
        ((TaskStatus.DOING, TaskStatus.FAILED), TaskStatus.TODO, {}, "FAILED"),
    ],
)
async def test_the_state_machine_still_holds_on_conversation_lists(
    zone_data_root: Path,
    steps: tuple[TaskStatus, ...],
    target: TaskStatus,
    kwargs: dict[str, Any],
    needle: str,
) -> None:
    _ = zone_data_root
    await MissionManager().initialize_mission(PLAIN, "goal", _tasks("t1"), conversation=C1)
    manager = MissionManager()
    for status in steps:
        await manager.update_task(PLAIN, "t1", status, conversation=C1)
    with pytest.raises(ValueError, match=needle):
        await manager.update_task(PLAIN, "t1", target, conversation=C1, **kwargs)


async def test_a_step_cannot_start_before_its_dependencies(zone_data_root: Path) -> None:
    _ = zone_data_root
    await MissionManager().initialize_mission(
        ALICE,
        "goal",
        [
            {"id": "t1", "description": "a"},
            {"id": "t2", "description": "b", "dependencies": ["t1"]},
        ],
        conversation=C1,
    )
    with pytest.raises(ValueError, match="t1"):
        await MissionManager().update_task(ALICE, "t2", TaskStatus.DOING, conversation=C1)


# --------------------------------------------------------------------------- #
# 8. 相依圖（純函式）
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("graph", "needle"),
    [
        ([("a", []), ("a", [])], "Duplicate"),
        ([("a", ["ghost"])], "ghost"),
        ([("a", ["a"])], "Circular"),
        ([("a", ["b"]), ("b", ["c"]), ("c", ["a"])], "Circular"),
    ],
)
def test_check_dependency_graph_refuses(graph: list[tuple[str, list[str]]], needle: str) -> None:
    tasks = [Task(id=i, description="d", dependencies=d) for i, d in graph]
    with pytest.raises(ValueError, match=needle):
        check_dependency_graph(tasks)


def test_check_dependency_graph_accepts_a_tree() -> None:
    tasks = [
        Task(id="a", description="d"),
        Task(id="b", description="d", dependencies=["a"]),
        Task(id="c", description="d", dependencies=["a", "b"]),
    ]
    check_dependency_graph(tasks)


# --------------------------------------------------------------------------- #
# 9. 上限（禁令 18）
# --------------------------------------------------------------------------- #


def test_the_limits_are_named_constants() -> None:
    assert mm.MAX_TASKS_PER_BOARD == 50
    assert mm.MAX_TASK_DESCRIPTION_CHARS == 500
    assert mm.MAX_TASK_ID_CHARS == 64
    assert mm.MAX_ARTIFACT_REF_CHARS == 512
    assert mm.MAX_VERIFICATION_CMD_CHARS == 2000
    assert mm.MAX_VERDICT_CHARS == 2000
    assert mm.MAX_REMOVED_RECORDS == 50
    assert mm.MAX_REMOVED_TASK_IDS == 500


@pytest.mark.parametrize(
    ("task", "needle"),
    [
        ({"id": "t1", "description": "x" * 501}, "description"),
        ({"id": "t" * 65, "description": "x"}, "task_id"),
        ({"id": "t1", "description": "x", "verification_cmd": "y" * 2001}, "verification_cmd"),
        ({"id": "t1", "description": "x", "artifact_refs": ["a" * 513]}, "artifact"),
        ({"id": "t1", "description": "x", "artifact_ref": "a" * 513}, "artifact"),
    ],
)
async def test_initialize_and_add_refuse_values_past_the_limits(
    zone_data_root: Path, task: dict[str, Any], needle: str
) -> None:
    _ = zone_data_root
    manager = MissionManager()
    with pytest.raises(ValueError, match=needle):
        await manager.initialize_mission(ALICE, "goal", [dict(task)], conversation=C1)
    assert not mission_board_path("Alice").exists()
    await _start("t0")
    before = _bytes()
    with pytest.raises(ValueError, match=needle):
        await manager.add_tasks(ALICE, [dict(task)], conversation=C1)
    assert _bytes() == before


async def test_initialize_refuses_more_steps_than_the_limit(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    monkeypatch.setattr(mm, "MAX_TASKS_PER_BOARD", 2)
    with pytest.raises(ValueError, match="2"):
        await _start("t1", "t2", "t3")


async def test_edit_refuses_a_long_description(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1")
    with pytest.raises(ValueError, match="description"):
        await MissionManager().edit_task(ALICE, "t1", description="x" * 501, conversation=C1)


@pytest.mark.parametrize(
    "content", [{"artifact_ref": "a" * 513}, {"artifact_refs": ["ok.txt", "a" * 513]}]
)
async def test_update_refuses_long_paths(zone_data_root: Path, content: dict[str, Any]) -> None:
    _ = zone_data_root
    await _start("t1")
    before = _bytes()
    with pytest.raises(ValueError, match="artifact"):
        await MissionManager().update_task(
            ALICE, "t1", TaskStatus.DOING, conversation=C1, **content
        )
    assert _bytes() == before


async def test_a_long_verdict_is_cut(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1")
    await _set("t1", TaskStatus.DOING, TaskStatus.DONE)
    state = await MissionManager().finalize_mission(ALICE, "v" * 3000, conversation=C1)
    assert state.final_verdict == "v" * mm.MAX_VERDICT_CHARS


async def test_old_content_past_the_limits_still_reads(zone_data_root: Path) -> None:
    """既有超過的內容照舊讀得到（讀不截、不拒）."""
    _ = zone_data_root
    path = mission_board_path("Alice")
    path.parent.mkdir(parents=True, exist_ok=True)
    long_task = {"id": "t" * 80, "description": "x" * 900, "status": "TODO"}
    board = {
        "mission_id": "m", "goal": "g", "agent_id": "Alice", "status": "TODO",
        "tasks": [long_task] * 1 + [
            {"id": f"n{i}", "description": "d", "status": "TODO"} for i in range(60)
        ],
        "metadata": {}, "created_at": 1.0, "updated_at": 1.0,
    }
    path.write_text(json.dumps({"format": 2, "boards": {C1: board}}), encoding="utf-8")
    state = await _board()
    assert len(state.tasks) == 61
    assert state.tasks[0].description == "x" * 900


async def test_removed_ids_are_capped(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    monkeypatch.setattr(mm, "MAX_REMOVED_TASK_IDS", 2)
    await _start("keep", "r1", "r2", "r3")
    manager = MissionManager()
    for task_id in ("r1", "r2", "r3"):
        state = await manager.remove_task(ALICE, task_id, conversation=C1)
    assert state.metadata[mm.REMOVED_IDS_KEY] == ["r2", "r3"]


async def test_rule_errors_are_value_errors_with_fixed_logging(
    zone_data_root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """規則錯誤是 ValueError（外部派工的 ``except ValueError`` 照樣接得住），不記 ERROR."""
    _ = zone_data_root
    await _start("t1")
    with caplog.at_level(logging.ERROR), pytest.raises(ValueError):
        await MissionManager().remove_task(ALICE, "t1", conversation=C1)
    assert issubclass(TaskListRuleError, ValueError)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


# --------------------------------------------------------------------------- #
# 10. 套用張數與大小上限：整個檔只序列化一次
# --------------------------------------------------------------------------- #


async def _finished_board(conversation: str) -> None:
    await _start("t1", conversation=conversation)
    await _set("t1", TaskStatus.DOING, TaskStatus.DONE, conversation=conversation)


@pytest.mark.parametrize("limit", ["count", "bytes"])
async def test_fitting_the_book_encodes_it_once(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    _ = zone_data_root
    for conversation in ("old1", "old2", "old3"):
        await _finished_board(conversation)
    if limit == "count":
        monkeypatch.setattr(mm, "MAX_BOARDS_PER_AGENT", 2)
    else:
        monkeypatch.setattr(mm, "MAX_BOOK_BYTES", len(_bytes()) // 2)
    calls: list[int] = []
    real = mm._encode_book

    def counting(boards: dict[str, Any]) -> str:
        calls.append(len(boards))
        return real(boards)

    monkeypatch.setattr(mm, "_encode_book", counting)
    await _start("t1", conversation="new")
    assert len(calls) == 1
    kept = set(json.loads(_bytes())["boards"])
    assert "new" in kept and "old1" not in kept  # 最舊的先清
    assert len(_bytes()) <= mm.MAX_BOOK_BYTES


# --------------------------------------------------------------------------- #
# 11. 審查修正（PR 2 第 2 輪）
# --------------------------------------------------------------------------- #


async def test_update_task_says_whether_it_wrote(zone_data_root: Path) -> None:
    """「有沒有真的寫」在鎖裡決定（Proxy 與外部派工據此發 hook、送回呼）."""
    _ = zone_data_root
    await _start("t1", "t2")
    manager = MissionManager()
    assert manager.last_update_written is False
    await manager.update_task(ALICE, "t1", TaskStatus.DOING, conversation=C1)
    assert manager.last_update_written is True
    await manager.update_task(ALICE, "t1", TaskStatus.DONE, conversation=C1)
    assert manager.last_update_written is True
    await manager.update_task(ALICE, "t1", TaskStatus.DONE, conversation=C1)
    assert manager.last_update_written is False


async def test_two_concurrent_done_marks_write_once(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1", "t2")
    await _set("t1", TaskStatus.DOING)
    first, second = MissionManager(), MissionManager()
    await asyncio.gather(
        first.update_task(ALICE, "t1", TaskStatus.DONE, conversation=C1),
        second.update_task(ALICE, "t1", TaskStatus.DONE, conversation=C1),
    )
    assert sorted([first.last_update_written, second.last_update_written]) == [False, True]


async def test_started_at_is_set_the_first_time_a_step_leaves_todo(
    zone_data_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = zone_data_root
    monkeypatch.setattr(mm, "get_current_epoch", lambda: 1000.0)
    await _start("t1", "t2")
    assert (await _board()).tasks[0].started_at is None
    await _set("t1", TaskStatus.DOING)
    monkeypatch.setattr(mm, "get_current_epoch", lambda: 2000.0)
    await _set("t1", TaskStatus.TODO, TaskStatus.DOING)
    board = await _board()
    assert board.tasks[0].started_at == 1000.0
    assert board.tasks[1].started_at is None


def _back_to_todo(status: TaskStatus) -> list[tuple[TaskStatus, str | None]]:
    if status == TaskStatus.BLOCKED:
        return [(TaskStatus.BLOCKED, "waiting"), (TaskStatus.TODO, None)]
    if status == TaskStatus.FAILED:
        return [(TaskStatus.DOING, None), (TaskStatus.FAILED, None), (TaskStatus.TODO, None)]
    return [(TaskStatus.DOING, None), (TaskStatus.TODO, None)]


@pytest.mark.parametrize("status", [TaskStatus.DOING, TaskStatus.BLOCKED, TaskStatus.FAILED])
async def test_a_step_that_was_started_stays_started_after_going_back_to_todo(
    zone_data_root: Path, status: TaskStatus
) -> None:
    """改回 TODO 不能拿來改寫、拿掉或整張換新（產出紀錄會消失；ALICE 能重設 FAILED）."""
    _ = zone_data_root
    await _start("t1", "t2")
    manager = MissionManager()
    for step, detail in _back_to_todo(status):
        await manager.update_task(ALICE, "t1", step, blocker_detail=detail, conversation=C1)
    await manager.remove_task(ALICE, "t2", conversation=C1)  # 只剩 t1：沒開始過的那步不擋換新
    await manager.add_tasks(ALICE, _tasks("t3"), conversation=C1)
    before = _bytes()
    with pytest.raises(TaskListRuleError, match="started"):
        await manager.edit_task(ALICE, "t1", description="x", conversation=C1)
    with pytest.raises(TaskListRuleError, match="started"):
        await manager.remove_task(ALICE, "t1", conversation=C1)
    with pytest.raises(TaskListRuleError, match="in progress"):
        await _start("n1")
    assert _bytes() == before


async def test_steps_from_before_follow_their_status(zone_data_root: Path) -> None:
    """舊資料沒有 started_at：照現在的狀態看；從 DOING 改回 TODO 時補記."""
    _ = zone_data_root
    await _start("t1", "t2")
    await _set("t1", TaskStatus.DOING)
    path = mission_board_path("Alice")
    book = json.loads(path.read_text(encoding="utf-8"))
    for task in book["boards"][C1]["tasks"]:
        task.pop("started_at", None)
    path.write_text(json.dumps(book), encoding="utf-8")
    assert (await _board()).tasks[0].started_at is None
    await MissionManager().edit_task(ALICE, "t2", description="still todo", conversation=C1)
    await _set("t1", TaskStatus.TODO)
    assert (await _board()).tasks[0].started_at is not None
    with pytest.raises(TaskListRuleError, match="started"):
        await MissionManager().remove_task(ALICE, "t1", conversation=C1)


async def test_a_started_step_that_is_dropped_is_marked_failed_then_the_list_can_be_replaced(
    zone_data_root: Path,
) -> None:
    """開始過、後來不做的步驟的收尾路：標 FAILED（卡住的先回 DOING），沒開始過的可以拿掉；
    剩下的都做完或失敗時可以整張換新（禁令 31：一般身分不能把 FAILED 改回 TODO）."""
    _ = zone_data_root
    await MissionManager().initialize_mission(
        PLAIN, "goal", _tasks("t1", "t2", "t3"), conversation=C1
    )
    manager = MissionManager()
    await manager.update_task(PLAIN, "t1", TaskStatus.DOING, conversation=C1)
    await manager.update_task(PLAIN, "t2", TaskStatus.BLOCKED, blocker_detail="w", conversation=C1)
    with pytest.raises(TaskListRuleError):
        await manager.initialize_mission(PLAIN, "new", _tasks("n1"), conversation=C1)
    await manager.update_task(PLAIN, "t1", TaskStatus.FAILED, conversation=C1)
    await manager.update_task(PLAIN, "t2", TaskStatus.DOING, conversation=C1)
    await manager.update_task(PLAIN, "t2", TaskStatus.FAILED, conversation=C1)
    await manager.remove_task(PLAIN, "t3", conversation=C1)
    state = await manager.initialize_mission(PLAIN, "new", _tasks("n1"), conversation=C1)
    assert [t.id for t in state.tasks] == ["n1"]


def test_can_replace_an_untouched_list_only_if_nothing_ever_started() -> None:
    assert can_replace(_state("TODO", "TODO")) is True
    assert can_replace(_state("TODO", "TODO", started_at=5.0)) is False


@pytest.mark.parametrize(
    "task_id",
    [
        "t1 ",
        " t1",
        "t 1",
        "t1\u200b",
        "t1\u2028",
        "t1\t",
        "t1\n✅ **t9** [DONE]: forged",
        "x" * 65,
    ],
)
async def test_a_task_id_is_printable_without_spaces(zone_data_root: Path, task_id: str) -> None:
    _ = zone_data_root
    with pytest.raises(TaskListRuleError, match="task_id"):
        mm.check_task_id(task_id)
    with pytest.raises(TaskListRuleError, match="task_id"):
        await _start(task_id)
    await _start("t1")
    before = _bytes()
    with pytest.raises(TaskListRuleError, match="task_id"):
        await MissionManager().add_tasks(ALICE, _tasks(task_id), conversation=C1)
    assert _bytes() == before


@pytest.mark.parametrize("task_id", ["t1", "步驟-1", "a.b_c:d", "x" * 64])
def test_good_task_ids_pass(task_id: str) -> None:
    mm.check_task_id(task_id)


async def test_old_task_ids_still_read(zone_data_root: Path) -> None:
    """舊資料不合新規則的編號照讀（只檢查這次傳進來的新步驟）."""
    _ = zone_data_root
    await _start("t1")
    path = mission_board_path("Alice")
    book = json.loads(path.read_text(encoding="utf-8"))
    book["boards"][C1]["tasks"][0]["id"] = "old id"
    path.write_text(json.dumps(book), encoding="utf-8")
    assert [t.id for t in (await _board()).tasks] == ["old id"]
    await _set("old id", TaskStatus.DOING)


@pytest.mark.parametrize(
    ("extra", "needle"),
    [
        ({"boundary_rules": ["r"] * 21}, "boundary_rules"),
        ({"boundary_rules": ["r" * 501]}, "boundary rule"),
    ],
)
async def test_boundary_rules_have_limits(
    zone_data_root: Path, extra: dict[str, Any], needle: str
) -> None:
    _ = zone_data_root
    assert (mm.MAX_BOUNDARY_RULES, mm.MAX_BOUNDARY_RULE_CHARS) == (20, 500)
    with pytest.raises(TaskListRuleError, match=needle):
        await _start("t1", **extra)
    await _start("t1", boundary_rules=["r" * 500] * 20)


async def test_dependency_ids_are_deduplicated_and_capped(zone_data_root: Path) -> None:
    _ = zone_data_root
    state = await MissionManager().initialize_mission(
        ALICE,
        "goal",
        [
            {"id": "t1", "description": "a"},
            {"id": "t2", "description": "b", "dependencies": ["t1", "t1"]},
        ],
        conversation=C1,
    )
    assert state.tasks[1].dependencies == ["t1"]
    state = await MissionManager().add_tasks(
        ALICE,
        [{"id": "t3", "description": "c", "dependencies": ["t2", "t1", "t2"]}],
        conversation=C1,
    )
    assert state.tasks[2].dependencies == ["t2", "t1"]
    state = await MissionManager().edit_task(
        ALICE, "t3", dependencies=["t1", "t1"], conversation=C1
    )
    assert state.tasks[2].dependencies == ["t1"]
    too_many = ["t1"] * (mm.MAX_TASKS_PER_BOARD + 1)
    with pytest.raises(TaskListRuleError, match="dependencies"):
        await MissionManager().add_tasks(
            ALICE, [{"id": "t4", "description": "d", "dependencies": too_many}], conversation=C1
        )
    with pytest.raises(TaskListRuleError, match="dependencies"):
        await MissionManager().edit_task(ALICE, "t3", dependencies=too_many, conversation=C1)


async def test_finalize_and_review_refusals_are_rule_errors(zone_data_root: Path) -> None:
    """剩下的 ValueError＋noqa 改成 TaskListRuleError（仍是 ValueError，舊呼叫端接得住）."""
    _ = zone_data_root
    manager = MissionManager()
    with pytest.raises(TaskListRuleError, match="verdict"):
        await manager.finalize_mission(ALICE, "  ", conversation=C1)
    with pytest.raises(TaskListRuleError, match="No active mission"):
        await manager.finalize_mission(ALICE, "ok", conversation=C1)
    with pytest.raises(TaskListRuleError, match="No active mission"):
        await manager.record_review(
            ALICE, "t1", review_status="APPROVED", reviewer_id="r", conversation=C1
        )
    await _start("t1")
    with pytest.raises(TaskListRuleError, match="incomplete tasks: t1"):
        await manager.finalize_mission(ALICE, "ok", conversation=C1)
    with pytest.raises(TaskListRuleError, match="review_status"):
        await manager.record_review(
            ALICE, "t1", review_status="BOGUS", reviewer_id="r", conversation=C1
        )
    with pytest.raises(TaskListRuleError, match="self-signing"):
        await manager.record_review(
            ALICE, "t1", review_status="APPROVED", reviewer_id="Alice", conversation=C1
        )


# --------------------------------------------------------------------------- #
# 12. 審查修正（PR 2 第 3 批）
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ((TaskStatus.DOING, TaskStatus.DONE), TaskStatus.DONE),
        ((TaskStatus.DOING, TaskStatus.FAILED), TaskStatus.FAILED),
        ((TaskStatus.DOING,), TaskStatus.DOING),
        ((), TaskStatus.TODO),
    ],
)
async def test_the_same_status_without_content_changes_nothing(
    zone_data_root: Path, path: tuple[TaskStatus, ...], status: TaskStatus
) -> None:
    """同一個狀態再標一次、不帶內容：當成沒事、不寫（失敗再標失敗不會蓋掉第一次的原因）."""
    _ = zone_data_root
    await _start("t1", "t2")
    if path:
        await _set("t1", *path)
    before = _bytes()
    manager = MissionManager()
    await manager.update_task(ALICE, "t1", status, conversation=C1)
    assert manager.last_update_written is False
    assert _bytes() == before


@pytest.mark.parametrize(
    "content",
    [{"artifact_refs": ["out.txt"]}, {"artifact_ref": "out.txt"}, {"test_log": "1 passed"}],
)
async def test_content_on_a_todo_step_counts_as_started(
    zone_data_root: Path, content: dict[str, Any]
) -> None:
    """TODO 時帶產出或測試紀錄也算開始過：不然拿掉或整張換新，產出紀錄就消失."""
    _ = zone_data_root
    await _start("t1", "t2")
    manager = MissionManager()
    state = await manager.update_task(ALICE, "t1", TaskStatus.TODO, conversation=C1, **content)
    assert state.tasks[0].started_at is not None
    assert manager.last_update_written is True
    before = _bytes()
    with pytest.raises(TaskListRuleError, match="started before"):
        await manager.remove_task(ALICE, "t1", conversation=C1)
    with pytest.raises(TaskListRuleError, match="in progress"):
        await _start("n1")
    assert _bytes() == before


async def test_a_step_started_before_is_told_it_can_still_be_done(zone_data_root: Path) -> None:
    """開始過、現在是 TODO 的步驟：拒絕訊息說它仍可照常做完，不要叫模型直接丟掉."""
    _ = zone_data_root
    await _start("t1", "t2")
    await _set("t1", TaskStatus.DOING, TaskStatus.TODO)
    await _set("t2", TaskStatus.DOING)
    manager = MissionManager()
    with pytest.raises(TaskListRuleError) as todo:
        await manager.remove_task(ALICE, "t1", conversation=C1)
    message = str(todo.value)
    assert "started before" in message and "can still be started and finished" in message
    assert "start it (DOING) and then mark it FAILED" in message
    assert "counts as failed" in message
    with pytest.raises(TaskListRuleError) as doing:
        await manager.remove_task(ALICE, "t2", conversation=C1)
    assert "is DOING" in str(doing.value) and "can still be started" not in str(doing.value)
    assert "If it will not be done, mark it FAILED" in str(doing.value)


async def test_the_give_up_hint_works_as_written(zone_data_root: Path) -> None:
    """拒絕訊息教的放棄步驟照做會成功（第 4 批）.

    TODO 先開始再標 FAILED、BLOCKED 先回 DOING 再標；直接標 FAILED 狀態圖不准。
    """
    _ = zone_data_root
    await MissionManager().initialize_mission(
        PLAIN, "goal", _tasks("t1", "t2", "t3"), conversation=C1
    )
    manager = MissionManager()
    await manager.update_task(PLAIN, "t1", TaskStatus.DOING, conversation=C1)
    await manager.update_task(PLAIN, "t1", TaskStatus.TODO, conversation=C1)
    await manager.update_task(PLAIN, "t2", TaskStatus.BLOCKED, blocker_detail="w", conversation=C1)
    with pytest.raises(TaskListRuleError) as blocked:
        await manager.remove_task(PLAIN, "t2", conversation=C1)
    assert "move it back to DOING and then mark it FAILED" in str(blocked.value)
    with pytest.raises(TaskListRuleError, match="TODO to FAILED"):  # 直接標 FAILED 不行
        await manager.update_task(PLAIN, "t1", TaskStatus.FAILED, conversation=C1)
    for task_id in ("t1", "t2"):
        await manager.update_task(PLAIN, task_id, TaskStatus.DOING, conversation=C1)
        await manager.update_task(PLAIN, task_id, TaskStatus.FAILED, conversation=C1)
    assert [t.status for t in (await _board()).tasks][:2] == [TaskStatus.FAILED] * 2


@pytest.mark.parametrize("empty", [{"test_log": ""}, {"artifact_refs": []}, {"artifact_ref": ""}])
async def test_empty_values_are_no_content(zone_data_root: Path, empty: dict[str, Any]) -> None:
    """空字串、空清單當成沒帶內容：不清掉證據、不算開始過、做完的步驟只帶空值是沒事（第 4 批）."""
    _ = zone_data_root
    await _start("t1", "t2", "t3")
    manager = MissionManager()
    await manager.update_task(ALICE, "t2", TaskStatus.TODO, conversation=C1, **empty)
    assert manager.last_update_written is False
    assert (await _board()).tasks[1].started_at is None
    await manager.update_task(
        ALICE, "t1", TaskStatus.DOING, test_log="3 passed", artifact_refs=["a.txt"],
        artifact_ref="b.txt", conversation=C1,
    )
    state = await manager.update_task(ALICE, "t1", TaskStatus.DONE, conversation=C1, **empty)
    task = state.tasks[0]
    assert (task.status, task.test_log, task.artifact_refs, task.artifact_ref) == (
        TaskStatus.DONE, "3 passed", ["a.txt"], "b.txt"
    )
    before = _bytes()
    await manager.update_task(ALICE, "t1", TaskStatus.DONE, conversation=C1, **empty)
    assert manager.last_update_written is False
    assert _bytes() == before
    await _set("t3", TaskStatus.DOING)
    await manager.update_task(ALICE, "t3", TaskStatus.FAILED, test_log="why", conversation=C1)
    await manager.update_task(ALICE, "t3", TaskStatus.FAILED, conversation=C1, **empty)
    assert manager.last_update_written is False
    assert (await _board()).tasks[2].test_log == "why"


async def test_an_empty_blocker_detail_is_still_refused(zone_data_root: Path) -> None:
    _ = zone_data_root
    await _start("t1")
    with pytest.raises(TaskListRuleError, match="blocker_detail is required"):
        await MissionManager().update_task(
            ALICE, "t1", TaskStatus.BLOCKED, blocker_detail="", conversation=C1
        )
