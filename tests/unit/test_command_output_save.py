"""指令輸出存進個人空間（第 22 項 E2）：四條路徑、子代理的去處、刪舊檔、寫不進去.

用真的 ``execute_command`` 與 ResourceManager，data 根換到 ``zone_data_root``（``tmp_path``），不碰
``data/``；指令本身換成假的 ``_execute_core``（輸出由測試給）。
"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest
from src.models.identity import AgentIdentity
from src.services import command_output_store as store
from src.services import destructive_ops, tool_errors
from src.tools import subagent_tools, terminal
from src.tools.builtin.schemas import builtin_tools_schema
from src.utils import command_output_file as cof
from src.utils.command_output_buffer import CommandOutput
from src.utils.presence import PARENT_IDENTITY, SUBAGENT_PROJECT_COMMANDS

from tests.support.links import make_dir_link
from tests.support.zone_records import expect_zone_refusal

if TYPE_CHECKING:
    from pathlib import Path

ALICE = AgentIdentity.for_role("Alice", "Owner", capabilities=[])
SUB = AgentIdentity.for_role("__subagent_0123abcd__", "Subagent", capabilities=[])
_EPOCH = 1_796_110_200.0


@pytest.fixture(autouse=True)
def _clean_async_state():
    terminal.reset_async_state_for_test()
    yield
    terminal.reset_async_state_for_test()


@pytest.fixture
def alice_drive(zone_data_root: Path) -> Path:
    drive = zone_data_root / "personal_drive" / "Alice"
    drive.mkdir(parents=True)
    return drive


def _saved_files(drive: Path) -> list[Path]:
    folder = drive / "outputs" / "commands"
    return sorted(folder.iterdir()) if folder.is_dir() else []


def _body(data: bytes) -> bytes:
    return data.partition(cof.OUTPUT_MARKER.encode())[2]


def _note(result: str) -> dict[str, Any]:
    """結果裡的存檔資訊：JSON 看欄位，文字看第一行."""
    if tool_errors.is_structured_payload(result):
        return json.loads(result)["saved_output"]
    first = result.partition("\n")[0]
    assert first.startswith("Full output saved: "), first
    path, _, rest = first.removeprefix("Full output saved: ").partition(" (")
    inside, _, where = rest.partition(") in ")
    size, _, digest = inside.partition(" bytes, sha256 ")
    return {"path": path, "bytes": int(size), "sha256": digest, "where": where}


def _check(drive: Path, note: dict[str, Any]) -> bytes:
    """檔案真的在那裡，大小與指紋對得上檔案的位元組."""
    data = (drive / note["path"]).read_bytes()
    assert len(data) == note["bytes"]
    assert cof.sha256_hex(data) == note["sha256"]
    return data


async def _run(**kwargs: Any) -> str:
    return await terminal.execute_command(
        identity=ALICE, session_id="s1", _call_id="c1", _ctx={"identity": ALICE}, **kwargs
    )


def test_the_tool_offers_save_output_and_asks_for_it_when_tests_run():
    schema = next(s for s in builtin_tools_schema if s["function"]["name"] == "execute_command")
    prop = schema["function"]["parameters"]["properties"]["save_output"]
    assert prop["type"] == "boolean" and prop["default"] is False
    assert "save_output=true" in schema["function"]["description"]
    assert schema["function"]["parameters"]["required"] == ["command"]


# --- 前景 --------------------------------------------------------------------


async def test_a_foreground_command_saves_everything_touka_received(alice_drive: Path):
    output = "第一行\r\n" + "x" * 50_000 + "\nend\n"  # 給模型時會截掉中間的長度
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=AsyncMock(return_value=(1, output, 9))),
    ):
        result = await _run(command="pytest -q", save_output=True)
    note = _note(result)
    assert note["path"].startswith("outputs/commands/") and note["path"].endswith(".txt")
    data = _check(alice_drive, note)
    assert _body(data) == output.encode()
    assert b"exit_code: 1" in data
    assert "[EXIT_CODE: 1]" in result  # 原本的結果照舊在後面


async def test_without_save_output_nothing_is_written(alice_drive: Path):
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=AsyncMock(return_value=(0, "ok", 1))),
    ):
        result = await _run(command="echo ok")
    assert not result.startswith(("Full output saved", "Output not saved"))
    assert _saved_files(alice_drive) == []


async def test_a_model_cannot_pick_the_file_name(alice_drive: Path):
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=AsyncMock(return_value=(0, "ok", 1))),
    ):
        await _run(command="echo ok", save_output=True, path="../../evil.txt", name="x")
    files = _saved_files(alice_drive)
    assert len(files) == 1 and cof.is_saved_file_name(files[0].name)


async def test_a_cancelled_foreground_command_saves_what_it_got(alice_drive: Path):
    started = asyncio.Event()

    async def _core(*_a: Any, output: CommandOutput, **_k: Any) -> tuple[int, str, int]:
        output.append("half of the output\n")
        started.set()
        await asyncio.Event().wait()
        raise AssertionError

    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=_core),
    ):
        task = asyncio.create_task(_run(command="pytest -q", save_output=True))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    (file,) = _saved_files(alice_drive)
    data = file.read_bytes()
    assert b"exit_code: stopped (output so far)" in data
    assert _body(data) == b"half of the output\n"


# --- 背景、等核准、被停止 ------------------------------------------------------


async def test_a_background_result_says_where_the_output_is(alice_drive: Path):
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=AsyncMock(return_value=(0, "bg-out\n", 5))),
    ):
        handle = json.loads(await _run(command="pytest", background=True, save_output=True))
        final = await terminal.get_command_result(
            execution_id=handle["execution_id"], wait_seconds=3, identity=ALICE
        )
    assert _body(_check(alice_drive, _note(final))) == b"bg-out\n"
    assert handle["execution_id"] in _note(final)["path"]
    assert final.count("Full output saved") == 1  # 只附一次


async def test_an_approved_command_is_saved_after_it_runs(alice_drive: Path):
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="CONFIRM"),
        patch.object(terminal, "_is_touka_ui_available", return_value=True),
        patch("src.routers.terminal.request_approval", AsyncMock(return_value=(True, {}))),
        patch.object(terminal, "_execute_core", new=AsyncMock(return_value=(0, "approved\n", 3))),
    ):
        pending = json.loads(await _run(command="rm x", save_output=True))
        assert pending["status"] == "approval_pending"
        final = await terminal.get_command_result(
            execution_id=pending["execution_id"], wait_seconds=3, identity=ALICE
        )
    assert _body(_check(alice_drive, _note(final))) == b"approved\n"
    assert final.count("Full output saved") == 1


async def test_a_rejected_command_saves_nothing(alice_drive: Path):
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="CONFIRM"),
        patch.object(terminal, "_is_touka_ui_available", return_value=True),
        patch("src.routers.terminal.request_approval", AsyncMock(return_value=(False, {}))),
    ):
        pending = json.loads(await _run(command="rm x", save_output=True))
        final = await terminal.get_command_result(
            execution_id=pending["execution_id"], wait_seconds=3, identity=ALICE
        )
    assert tool_errors.is_tool_error(final)
    assert _saved_files(alice_drive) == []


def _hanging_core(started: asyncio.Event):
    async def _core(
        *_a: Any, record: dict[str, Any] | None = None, **_k: Any
    ) -> tuple[int, str, int]:
        assert record is not None
        record["output"].append("partial line\n")
        started.set()
        await asyncio.Event().wait()
        raise AssertionError

    return _core


async def test_stop_command_saves_the_output_so_far_once_and_says_where(alice_drive: Path):
    started = asyncio.Event()
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=_hanging_core(started)),
    ):
        handle = json.loads(await _run(command="pytest", background=True, save_output=True))
        await started.wait()
        stopped = await terminal.stop_command(execution_id=handle["execution_id"], identity=ALICE)
        again = await terminal.get_command_result(
            execution_id=handle["execution_id"], identity=ALICE
        )
    assert tool_errors.is_tool_success(stopped)
    data = _check(alice_drive, _note(stopped))
    assert b"exit_code: stopped (output so far)" in data and _body(data) == b"partial line\n"
    assert len(_saved_files(alice_drive)) == 1  # 只存一份
    assert again == stopped
    assert json.loads(stopped)["preview"] == "partial line\n"


async def test_nothing_is_saved_while_the_agent_is_being_reset(alice_drive: Path):
    started = asyncio.Event()
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=_hanging_core(started)),
    ):
        handle = json.loads(await _run(command="pytest", background=True, save_output=True))
        await started.wait()
        destructive_ops.hold(ALICE)
        try:
            await terminal.stop_agent_commands(ALICE)
        finally:
            destructive_ops.release(ALICE)
        final = await terminal.get_command_result(
            execution_id=handle["execution_id"], identity=ALICE
        )
    assert _saved_files(alice_drive) == []
    assert json.loads(final)["saved_output"] == {"not_saved": store.AGENT_BUSY}


async def test_a_failed_write_does_not_change_the_command_result(alice_drive: Path):
    (alice_drive / "outputs").mkdir()
    (alice_drive / "outputs" / "commands").write_bytes(b"a file is in the way")
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=AsyncMock(return_value=(0, "ok\n", 1))),
    ):
        result = await _run(command="echo ok", save_output=True)
    first, _, rest = result.partition("\n")
    assert first == f"Output not saved: {store.WRITE_FAILED}"
    assert "[EXIT_CODE: 0]" in rest and "✅" in rest


# --- 刪舊檔 ------------------------------------------------------------------


async def _save(target: store.OutputTarget, exec_id: str, at: float = _EPOCH) -> cof.SaveNote:
    return await store.save_command_output(
        target, exec_id=exec_id, command="c", exit_code=0, stopped=False,
        started_at=at, finished_at=at, output=CommandOutput("o"),
    )


async def test_the_oldest_touka_files_are_removed_and_nothing_else(
    alice_drive: Path, tmp_path: Path
):
    folder = alice_drive / "outputs" / "commands"
    folder.mkdir(parents=True)
    names = [cof.saved_file_name(_EPOCH + i, f"{i:08x}") for i in range(cof.MAX_SAVED_OUTPUT_FILES)]
    for name in names:
        (folder / name).write_bytes(b"old")
    (folder / "notes.txt").write_bytes(b"mine")
    (folder / cof.saved_file_name(_EPOCH - 10, "dddddddd")).mkdir()  # 名稱像、但是資料夾
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    make_dir_link(folder / cof.saved_file_name(_EPOCH - 20, "eeeeeeee"), elsewhere)

    note = await _save(store.OutputTarget(ALICE), "ffffffff", _EPOCH + 100)
    assert isinstance(note, cof.SavedOutput)
    left = {p.name for p in folder.iterdir()}
    assert names[0] not in left  # 最舊的那個被刪
    assert set(names[1:]) <= left
    assert {"notes.txt", cof.saved_file_name(_EPOCH - 10, "dddddddd")} <= left
    assert cof.saved_file_name(_EPOCH - 20, "eeeeeeee") in left  # 連結不碰
    assert elsewhere.is_dir()


async def test_a_linked_commands_folder_is_refused(alice_drive: Path, tmp_path: Path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (alice_drive / "outputs").mkdir()
    make_dir_link(alice_drive / "outputs" / "commands", outside)
    with expect_zone_refusal("ZoneLinkRefusedError"):
        note = await _save(store.OutputTarget(ALICE), "ab12cd34")
    assert note == cof.NotSaved(store.WRITE_FAILED)
    assert list(outside.iterdir()) == []


# --- 子代理的去處 --------------------------------------------------------------


def _sub_ctx(parent: Any, *, narrow: bool = True) -> dict[str, Any]:
    return {"subagent_run": True, SUBAGENT_PROJECT_COMMANDS: narrow, PARENT_IDENTITY: parent}


def test_a_subagent_saves_into_the_soul_that_dispatched_it():
    assert store.resolve_target(SUB, _sub_ctx(ALICE)) == store.OutputTarget(
        ALICE, "0123abcd", cof.DISPATCHER_DRIVE
    )


def test_the_tag_is_read_from_the_id_the_subagent_really_gets():
    # 和 subagent_tools 派出時同一個寫法（第一輪審查：大寫代號的測試沒抓到真格式對不上）
    tag = uuid.uuid4().hex[:8]
    real = AgentIdentity.for_role(f"{subagent_tools._SUB_PREFIX}{tag}__", "Subagent")
    target = store.resolve_target(real, _sub_ctx(ALICE))
    assert target == store.OutputTarget(ALICE, tag, cof.DISPATCHER_DRIVE)


@pytest.mark.parametrize(
    "parent",
    [
        None,
        "Alice",
        AgentIdentity.for_role("DebugAgent", "Owner"),
        AgentIdentity(agent_id="owner@example.com", human_role="admin", is_human=True),
        AgentIdentity.for_role("Proxy", "Owner").model_copy(update={"human_role": "admin"}),
    ],
)
def test_a_subagent_whose_dispatcher_is_not_a_soul_saves_nothing(parent: Any):
    assert store.resolve_target(SUB, _sub_ctx(parent)) == cof.NotSaved(store.NOT_A_SOUL)


def test_a_subagent_without_the_project_switch_saves_nothing():
    assert store.resolve_target(SUB, _sub_ctx(ALICE, narrow=False)) == cof.NotSaved(
        store.NOT_A_SOUL
    )


def test_a_main_agent_saves_into_its_own_drive():
    assert store.resolve_target(ALICE, {"identity": ALICE}) == store.OutputTarget(ALICE)


async def test_the_subagent_file_name_carries_its_tag(alice_drive: Path):
    note = await _save(store.OutputTarget(ALICE, "0123abcd"), "ab12cd34")
    assert isinstance(note, cof.SavedOutput)
    assert note.path.endswith("-ab12cd34-sub0123abcd.txt")


async def test_a_missing_drive_is_not_created(zone_data_root: Path):
    note = await _save(store.OutputTarget(ALICE, "0123abcd"), "ab12cd34")
    assert note == cof.NotSaved(store.NO_DRIVE)
    assert not (zone_data_root / "personal_drive" / "Alice").exists()


async def test_nothing_is_saved_for_a_soul_being_deleted(alice_drive: Path):
    destructive_ops.hold(ALICE)
    try:
        note = await _save(store.OutputTarget(ALICE, "0123abcd"), "ab12cd34")
    finally:
        destructive_ops.release(ALICE)
    assert note == cof.NotSaved(store.AGENT_BUSY)
    assert _saved_files(alice_drive) == []


async def test_two_saves_at_once_both_land(alice_drive: Path):
    first, second = await asyncio.gather(
        _save(store.OutputTarget(ALICE), "aaaaaaaa"), _save(store.OutputTarget(ALICE), "bbbbbbbb")
    )
    assert isinstance(first, cof.SavedOutput) and isinstance(second, cof.SavedOutput)
    assert len(_saved_files(alice_drive)) == 2


# --- 第二輪審查：真的子代理、剛寫的不刪、重置等存檔、停止與存檔的先後 ----------------


class _SlowWrite:
    """讓寫檔停在執行緒裡（拿著鎖）：算指紋時等測試放行."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        self._real = cof.sha256_hex

    def __call__(self, data: bytes) -> str:
        self.entered.set()
        assert self.release.wait(5)
        return self._real(data)

    async def wait_entered(self) -> None:
        assert await asyncio.to_thread(self.entered.wait, 5)


async def test_a_real_subagent_command_lands_in_the_dispatchers_drive(
    alice_drive: Path, monkeypatch: pytest.MonkeyPatch
):
    turn_over = {"value": False}

    async def _core(*_a: Any, **_k: Any) -> tuple[int, str, int]:
        turn_over["value"] = True  # 跑到一半，派它的那一輪結束、行程被收掉
        return -1, "half\n", 5

    monkeypatch.setattr(terminal, "subagent_turn_over", lambda _ctx: turn_over["value"])
    sub = AgentIdentity.for_role(f"{subagent_tools._SUB_PREFIX}0123abcd__", "Subagent")
    ctx = {"identity": sub, **_sub_ctx(ALICE)}
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=_core),
    ):
        result = await terminal.execute_command(
            "pytest -q", sub, session_id="s1", _call_id="c1", _ctx=ctx, save_output=True
        )
    payload = json.loads(result)
    assert list(payload)[1] == "saved_output"  # 「那一輪結束」的說明照舊，存檔欄位排第二
    note = payload["saved_output"]
    assert note["saved_in"] == cof.DISPATCHER_DRIVE
    assert note["path"].endswith("-sub0123abcd.txt")
    data = _check(alice_drive, note)
    assert b"exit_code: stopped (output so far)" in data and _body(data) == b"half\n"


async def test_the_file_just_written_stays_when_newer_names_fill_the_folder(alice_drive: Path):
    folder = alice_drive / "outputs" / "commands"
    folder.mkdir(parents=True)
    newer = [
        cof.saved_file_name(_EPOCH + 1000 + i, f"{i:08x}")
        for i in range(cof.MAX_SAVED_OUTPUT_FILES)
    ]
    for name in newer:
        (folder / name).write_bytes(b"newer")
    note = await _save(store.OutputTarget(ALICE), "ffffffff", _EPOCH)  # 開始得早、跑得久
    assert isinstance(note, cof.SavedOutput)
    assert (alice_drive / note.path).is_file()
    assert len(list(folder.iterdir())) == cof.MAX_SAVED_OUTPUT_FILES


async def test_a_reset_waits_for_a_save_already_writing_and_later_saves_stop(
    alice_drive: Path, monkeypatch: pytest.MonkeyPatch
):
    slow = _SlowWrite()
    monkeypatch.setattr(cof, "sha256_hex", slow)
    writing = asyncio.create_task(_save(store.OutputTarget(ALICE), "aaaaaaaa"))
    await slow.wait_entered()
    queued = asyncio.create_task(_save(store.OutputTarget(ALICE), "bbbbbbbb"))
    await asyncio.sleep(0)  # 已經查過「沒在重置」，在等鎖
    destructive_ops.hold(ALICE)
    try:
        reset = asyncio.create_task(terminal.stop_agent_commands(ALICE))
        await asyncio.sleep(0.1)
        assert not reset.done()  # 寫到一半的還沒寫完，重置不往下清
        slow.release.set()
        await reset
        assert isinstance(await writing, cof.SavedOutput)
        assert await queued == cof.NotSaved(store.AGENT_BUSY)  # 拿到鎖時看到重置標記
        assert await _save(store.OutputTarget(ALICE), "cccccccc") == cof.NotSaved(store.AGENT_BUSY)
    finally:
        destructive_ops.release(ALICE)
    assert [p.name for p in _saved_files(alice_drive)] == [
        cof.saved_file_name(_EPOCH, "aaaaaaaa")
    ]


async def test_a_reset_of_a_subagent_does_not_leave_a_lock_behind():
    await terminal.stop_agent_commands(SUB)
    assert SUB.agent_id.casefold() not in store._LOCKS


async def test_a_second_cancel_while_saving_still_attaches_the_note(
    alice_drive: Path, monkeypatch: pytest.MonkeyPatch
):
    started = asyncio.Event()
    slow = _SlowWrite()
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=_hanging_core(started)),
    ):
        handle = json.loads(await _run(command="pytest", background=True, save_output=True))
        await started.wait()
        monkeypatch.setattr(cof, "sha256_hex", slow)
        stopping = asyncio.create_task(
            terminal.stop_command(execution_id=handle["execution_id"], identity=ALICE)
        )
        await slow.wait_entered()
        again = asyncio.create_task(terminal.stop_agent_commands(ALICE))  # 停止之後又碰上重置
        await asyncio.sleep(0.05)
        slow.release.set()
        await again
        stopped = await stopping
        final = await terminal.get_command_result(
            execution_id=handle["execution_id"], identity=ALICE
        )
    assert _body(_check(alice_drive, _note(stopped))) == b"partial line\n"
    assert final == stopped
    assert len(_saved_files(alice_drive)) == 1


async def test_stop_while_a_finished_command_is_saving_keeps_its_exit_code(
    alice_drive: Path, monkeypatch: pytest.MonkeyPatch
):
    slow = _SlowWrite()
    monkeypatch.setattr(cof, "sha256_hex", slow)
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=AsyncMock(return_value=(3, "done\n", 5))),
    ):
        handle = json.loads(await _run(command="pytest", background=True, save_output=True))
        await slow.wait_entered()
        stop = json.loads(
            await terminal.stop_command(execution_id=handle["execution_id"], identity=ALICE)
        )
        slow.release.set()
        final = await terminal.get_command_result(
            execution_id=handle["execution_id"], identity=ALICE
        )
    assert stop["final_status"] == "done"  # 已經跑完：停止不改結果
    assert "[EXIT_CODE: 3]" in final
    data = _check(alice_drive, _note(final))
    assert b"exit_code: 3" in data and _body(data) == b"done\n"
    assert len(_saved_files(alice_drive)) == 1


async def test_an_approved_command_stopped_mid_run_saves_what_it_got(alice_drive: Path):
    started = asyncio.Event()

    async def _core(*_a: Any, output: CommandOutput, **_k: Any) -> tuple[int, str, int]:
        output.append("approved half\n")
        started.set()
        await asyncio.Event().wait()
        raise AssertionError

    with (
        patch.object(terminal, "_classify_command_strategy", return_value="CONFIRM"),
        patch.object(terminal, "_is_touka_ui_available", return_value=True),
        patch("src.routers.terminal.request_approval", AsyncMock(return_value=(True, {}))),
        patch.object(terminal, "_execute_core", new=_core),
    ):
        pending = json.loads(await _run(command="rm x", save_output=True))
        await started.wait()
        stopped = await terminal.stop_command(execution_id=pending["execution_id"], identity=ALICE)
    data = _check(alice_drive, _note(stopped))
    assert b"exit_code: stopped (output so far)" in data and _body(data) == b"approved half\n"


async def test_stop_does_not_wait_forever_for_a_slow_save(
    alice_drive: Path, monkeypatch: pytest.MonkeyPatch
):
    started = asyncio.Event()
    slow = _SlowWrite()
    monkeypatch.setattr(terminal, "_SAVE_WAIT_SECONDS", 0.05)
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=_hanging_core(started)),
    ):
        handle = json.loads(await _run(command="pytest", background=True, save_output=True))
        await started.wait()
        monkeypatch.setattr(cof, "sha256_hex", slow)
        stopped = await terminal.stop_command(execution_id=handle["execution_id"], identity=ALICE)
        assert "saved_output" not in json.loads(stopped)  # 還沒寫完：先回停止結果
        slow.release.set()
        # 放行之後等存檔寫完（不靠固定的短暫停頓，忙的機器上才不會不穩）
        monkeypatch.setattr(terminal, "_SAVE_WAIT_SECONDS", 10.0)
        final = await terminal.get_command_result(
            execution_id=handle["execution_id"], identity=ALICE
        )
    assert _body(_check(alice_drive, _note(final))) == b"partial line\n"


@pytest.mark.parametrize("value", ["true", 1, "yes"])
async def test_a_save_output_that_is_not_a_boolean_says_nothing_was_saved(
    alice_drive: Path, value: Any
):
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=AsyncMock(return_value=(0, "ok", 1))),
    ):
        result = await _run(command="echo ok", save_output=value)
    assert result.partition("\n")[0] == f"Output not saved: {store.SAVE_OUTPUT_NOT_BOOL}"
    assert _saved_files(alice_drive) == []


def test_saves_still_queue_on_a_new_event_loop(alice_drive: Path):
    async def _two(first: str, second: str) -> list[cof.SaveNote]:
        return list(
            await asyncio.gather(
                _save(store.OutputTarget(ALICE), first), _save(store.OutputTarget(ALICE), second)
            )
        )

    for pair in (("aaaaaaaa", "bbbbbbbb"), ("cccccccc", "dddddddd")):
        notes = asyncio.run(_two(*pair))
        assert all(isinstance(note, cof.SavedOutput) for note in notes)
    assert len(_saved_files(alice_drive)) == 4


# --- 第三輪審查：檔名用結束時間、只存一次、只附一次 ------------------------------


async def test_a_long_command_is_named_by_when_it_finished_and_survives_the_next_save(
    alice_drive: Path,
):
    folder = alice_drive / "outputs" / "commands"
    folder.mkdir(parents=True)
    older = [
        cof.saved_file_name(_EPOCH + i, f"{i:08x}") for i in range(cof.MAX_SAVED_OUTPUT_FILES - 1)
    ]
    for name in older:
        (folder / name).write_bytes(b"old")
    long_run = await store.save_command_output(
        store.OutputTarget(ALICE), exec_id="aaaaaaaa", command="pytest", exit_code=0,
        stopped=False, started_at=_EPOCH - 3600, finished_at=_EPOCH + 500,
        output=CommandOutput("o"),
    )
    assert isinstance(long_run, cof.SavedOutput)
    assert long_run.path.endswith(cof.saved_file_name(_EPOCH + 500, "aaaaaaaa"))
    await _save(store.OutputTarget(ALICE), "bbbbbbbb", _EPOCH + 600)  # 下一次存檔
    assert (alice_drive / long_run.path).is_file()
    left = {p.name for p in folder.iterdir()}
    assert older[0] not in left and len(left) == cof.MAX_SAVED_OUTPUT_FILES


async def test_a_finished_command_still_saving_when_its_turn_ends_is_saved_and_noted_once(
    alice_drive: Path, monkeypatch: pytest.MonkeyPatch
):
    # 子代理收尾、派它的那一輪結束時會 stop_agent_commands（沒有重置標記）：跑完正在存的不能
    # 再存一份「已停止」，位置也只附一次
    slow = _SlowWrite()
    monkeypatch.setattr(cof, "sha256_hex", slow)
    with (
        patch.object(terminal, "_classify_command_strategy", return_value="ALLOW"),
        patch.object(terminal, "_execute_core", new=AsyncMock(return_value=(3, "done\n", 5))),
    ):
        handle = json.loads(await _run(command="pytest", background=True, save_output=True))
        await slow.wait_entered()
        ending = asyncio.create_task(terminal.stop_agent_commands(ALICE))
        await asyncio.sleep(0.05)
        slow.release.set()
        await ending
        final = await terminal.get_command_result(
            execution_id=handle["execution_id"], identity=ALICE
        )
    assert "[EXIT_CODE: 3]" in final
    assert final.count("Full output saved") == 1
    (file,) = _saved_files(alice_drive)
    assert b"exit_code: 3" in file.read_bytes()
