"""指令輸出存進個人空間（第 22 項 E2）：四條路徑、子代理的去處、刪舊檔、寫不進去.

用真的 ``execute_command`` 與 ResourceManager，data 根換到 ``zone_data_root``（``tmp_path``），不碰
``data/``；指令本身換成假的 ``_execute_core``（輸出由測試給）。
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import pytest
from src.models.identity import AgentIdentity
from src.services import command_output_store as store
from src.services import destructive_ops, tool_errors
from src.tools import terminal
from src.tools.builtin.schemas import builtin_tools_schema
from src.utils import command_output_file as cof
from src.utils.presence import PARENT_IDENTITY, SUBAGENT_PROJECT_COMMANDS

from tests.support.links import make_dir_link
from tests.support.zone_records import expect_zone_refusal

if TYPE_CHECKING:
    from pathlib import Path

ALICE = AgentIdentity.for_role("Alice", "Owner", capabilities=[])
SUB = AgentIdentity.for_role("__SUBAGENT_0123abcd__", "Subagent", capabilities=[])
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
    size, _, digest = rest.rstrip(")").partition(" bytes, sha256 ")
    return {"path": path, "bytes": int(size), "sha256": digest}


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

    async def _core(*_a: Any, parts: list[str] | None = None, **_k: Any) -> tuple[int, str, int]:
        assert parts is not None
        parts.append("half of the output\n")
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
        record["output"] = "partial line\n"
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
        started_at=at, finished_at=at, output="o",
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
    assert store.resolve_target(SUB, _sub_ctx(ALICE)) == store.OutputTarget(ALICE, "0123abcd")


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
