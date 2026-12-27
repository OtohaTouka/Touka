"""電腦上的每個資料夾只有使用者挑的靈魂能用（ADR-0376）：列工具、看檔案、搬移清單、跑程式.

名單檔本身在 ``test_local_folder_souls_security.py``；這裡用真的通道、真的名單、假的小幫手。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from src.models.identity import AgentIdentity
from src.models.local_bridge import LocalFolderReport, LocalJobResult
from src.services import local_execution as execution_module
from src.services import local_folder_access as access_module
from src.services import tool_previews as preview_module
from src.services.local_folder_access import FolderPass, Seen, files_state, programs_state
from src.services.local_folder_souls import folder_key
from src.services.local_runs import FolderGone
from src.services.tool_errors import extract_error_class
from src.services.tool_previews import LocalFilesPreviewer
from src.tools.builtin import local_helper as files_module
from src.tools.builtin.local_helper import LOCAL_DATA_NOTICE, local_files
from src.tools.builtin.local_terminal import _NOT_STARTED
from src.utils.local_bridge_gate import (
    AVAILABILITY_NO_FOLDER,
    AVAILABILITY_NOT_CHOSEN,
    AVAILABILITY_OFFERED,
    AVAILABILITY_PROGRAMS_ONLY,
    AVAILABILITY_SEE_HELPER,
    Asker,
    MayUse,
)

from tests.support.hook_wiring import SOUL
from tests.support.local_turn import (
    FOLDER,
    PERSON,
    PLACE,
    folder_report,
    local_rig,
    run_report,
    run_row,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from tests.support.local_turn import LocalRig

ASKER = Asker(PERSON, SOUL.agent_id)
OTHER = AgentIdentity.for_role(agent_id="OtherSoul", role="Owner", is_human=False)


def _report(revision: int = 2, omitted: int = 0, **folders: str) -> LocalFolderReport:
    """每個資料夾是 ``files`` 或 ``runs``，暫停中的再加 ``paused``；位置照名稱."""
    return LocalFolderReport(
        protocol=5, instance="I" * 22, revision=revision, exposed=False, omitted=omitted,
        folders=[
            {"name": name, "path": f"Disk/{name}", "writable": True, "usable": "paused" not in kind,
             "executable": "files" not in kind}
            for name, kind in folders.items()
        ],
    )  # fmt: skip


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalRig]:
    async with local_rig(tmp_path, monkeypatch) as made:
        for module in (files_module, preview_module):
            for name in ("get_local_bridge", "get_local_pairing_store"):
                monkeypatch.setattr(module, name, made.wiring[name])
            monkeypatch.setattr(module, "has_another_owner", lambda *_who: False)
        yield made


async def _pick(rig: LocalRig, *names: str, soul: AgentIdentity = SOUL) -> None:
    for name in names:
        await rig.souls.add(PERSON, folder_key(f"Disk/{name}"), name, [soul.agent_id])


async def _files(rig: LocalRig, action: str, **args: Any) -> str:
    return await local_files(action=action, _ctx=rig.ctx, model=SOUL.agent_id, **args)


async def _helper_is(rig: LocalRig, version: str) -> None:
    """小幫手換成這一版，等它下一次來問."""
    rig.helper.version = version
    async with asyncio.timeout(5):
        while rig.bridge.helper_version != version:
            await asyncio.sleep(0.01)


def _helper_does(rig: LocalRig, action: str, **data: Any) -> None:
    rig.helper.on[action] = lambda _job: LocalJobResult(status="ok", data=data)


# --- 列不列工具 ---


@pytest.mark.parametrize(
    ("folders", "picked", "files", "programs"),
    [
        ({}, "", AVAILABILITY_NO_FOLDER, AVAILABILITY_NO_FOLDER),
        ({"A": "files"}, "", AVAILABILITY_NOT_CHOSEN, AVAILABILITY_NO_FOLDER),
        ({"A": "files"}, "A", AVAILABILITY_OFFERED, AVAILABILITY_NO_FOLDER),
        ({"A": "runs"}, "", AVAILABILITY_NOT_CHOSEN, AVAILABILITY_NOT_CHOSEN),
        ({"A": "runs"}, "A", AVAILABILITY_PROGRAMS_ONLY, AVAILABILITY_OFFERED),
        ({"A": "runs", "B": "files"}, "B", AVAILABILITY_OFFERED, AVAILABILITY_NOT_CHOSEN),
        ({"A": "runs", "B": "files"}, "AB", AVAILABILITY_OFFERED, AVAILABILITY_OFFERED),
        # 給它的那個暫停中：不叫人去挑靈魂，也不叫人去開放，都做過了
        ({"A": "paused", "B": "runs"}, "A", AVAILABILITY_PROGRAMS_ONLY, AVAILABILITY_SEE_HELPER),
        # 名單上有，但現在沒有開放
        ({"B": "files"}, "A", AVAILABILITY_NOT_CHOSEN, AVAILABILITY_NO_FOLDER),
    ],
)
async def test_which_tools_a_soul_gets(
    rig: LocalRig, folders: dict[str, str], picked: str, files: str, programs: str
) -> None:
    rig.bridge.accept_report(1, _report(**folders))
    await _pick(rig, *picked)
    await _pick(rig, *folders, soul=OTHER)
    assert (files_state(ASKER), programs_state(ASKER)) == (files, programs)
    assert files_state(Asker("someone", SOUL.agent_id)) != AVAILABILITY_OFFERED


@pytest.mark.parametrize(
    ("folders", "picked", "files", "programs"),
    [
        ({"A": "runs"}, "", AVAILABILITY_NOT_CHOSEN, AVAILABILITY_NOT_CHOSEN),
        ({"A": "runs"}, "A", AVAILABILITY_OFFERED, AVAILABILITY_OFFERED),
        ({"A": "runs", "B": "files"}, "B", AVAILABILITY_OFFERED, AVAILABILITY_NOT_CHOSEN),
        ({"A": "paused", "B": "runs"}, "A", AVAILABILITY_SEE_HELPER, AVAILABILITY_SEE_HELPER),
    ],
)
async def test_which_tools_a_soul_gets_when_the_helper_shows_program_folders(
    rig: LocalRig, folders: dict[str, str], picked: str, files: str, programs: str
) -> None:
    """0.19.0 起，可以跑程式的資料夾也能直接看（ADR-0353 決定 6 的修訂）."""
    await _helper_is(rig, "0.19.0")
    rig.bridge.accept_report(1, _report(**folders))
    await _pick(rig, *picked)
    await _pick(rig, *folders, soul=OTHER)
    assert (files_state(ASKER), programs_state(ASKER)) == (files, programs)


@pytest.mark.parametrize(
    ("folders", "picked", "state"),
    [
        ({"B": "files"}, "A", AVAILABILITY_SEE_HELPER),  # 給它的那個可能就是沒列出來的
        ({"B": "files"}, "", AVAILABILITY_NOT_CHOSEN),
        ({}, "", AVAILABILITY_SEE_HELPER),  # 有開放，只是都沒列出來
    ],
)
async def test_folders_the_helper_left_out_are_not_called_missing(
    rig: LocalRig, folders: dict[str, str], picked: str, state: str
) -> None:
    await rig.souls.drop(PERSON, folder_key(PLACE), None)
    rig.bridge.accept_report(1, _report(omitted=1, **folders))
    await _pick(rig, *picked)
    assert files_state(ASKER) == state


async def test_naming_a_folder_that_was_left_out_points_at_the_helper(rig: LocalRig) -> None:
    rig.bridge.accept_report(1, _report(omitted=1, Mine="files"))
    await _pick(rig, "Mine")
    assert "left some open folders out" in await _files(rig, "read", path="Long/a.txt")
    rig.bridge.accept_report(1, _report(revision=3, Mine="files"))
    assert "left some open folders out" not in await _files(rig, "read", path="Long/a.txt")


async def test_before_the_helper_reports_a_picked_soul_still_sees_the_tools(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("src.services.local_bridge.FOLDER_REPORT_MAX_AGE_SECONDS", -1.0)
    assert files_state(ASKER) == programs_state(ASKER) == AVAILABILITY_OFFERED
    assert (
        files_state(Asker(PERSON, OTHER.agent_id))
        == programs_state(Asker(PERSON, OTHER.agent_id))
        == AVAILABILITY_NOT_CHOSEN
    )
    # 執行時不猜：請它稍後再試，什麼都沒送出去
    for said in (await _files(rig, "list"), await rig.run()):
        assert extract_error_class(said) == "upstream_error"
        assert "folders_unknown" in said
    assert rig.helper.named("list") == rig.helper.named("run") == []


# --- 看檔案、新建 ---


@pytest.mark.parametrize(
    ("action", "args"),
    [
        ("list", {"path": "Secret"}),
        ("list", {"path": "Secret/a", "depth": 2}),
        ("read", {"path": "secret/a.txt"}),
        ("create_folder", {"path": "SECRET/new"}),
        ("create_file", {"path": "Secret/a.txt", "content": "x"}),
        ("propose", {"items": [{"op": "delete", "path": "Secret/a"}], "reason": "r"}),
        (
            "propose",
            {"items": [{"op": "move", "path": "Mine/a", "to": "Secret/a"}], "reason": "r"},
        ),
        (
            "propose",
            {
                "items": [
                    {"op": "delete", "path": "Mine/a"},
                    {"op": "move", "path": "Secret/a", "to": "Mine/b"},
                ],
                "reason": "r",
            },
        ),
    ],
)
async def test_a_folder_that_is_not_its_own_looks_like_no_folder(
    rig: LocalRig, action: str, args: dict[str, Any]
) -> None:
    rig.bridge.accept_report(1, _report(Mine="files", Secret="files", Other="files"))
    await _pick(rig, "Mine")
    said = await _files(rig, action, **args)
    assert extract_error_class(said) == "resource_not_found"
    assert json.loads(said.removeprefix("❌ "))["open_folders"] == ["Mine"]
    assert "Other" not in said
    assert rig.helper.jobs == []
    preview = await _preview(rig, args) if action == "propose" else said
    assert (preview, rig.helper.jobs) == (said, [])


async def _preview(rig: LocalRig, args: dict[str, Any]) -> Any:
    async def announce() -> None:
        pytest.fail("the helper was asked")

    return await LocalFilesPreviewer().preview(
        {"action": "propose", **args}, rig.ctx, request_model=SOUL.agent_id, announce=announce
    )


async def test_its_own_folder_is_found_whatever_the_letter_case(rig: LocalRig) -> None:
    rig.bridge.accept_report(1, _report(Mine="files", Secret="files"))
    await _pick(rig, "Mine")
    _helper_does(rig, "read", text="hello")
    assert "hello" in await _files(rig, "read", path="mINE/a.txt")
    assert [job.args for job in rig.helper.named("read")] == [{"path": "mINE/a.txt"}]


@pytest.mark.parametrize("args", [{}, {"path": ""}])
async def test_listing_everything_shows_only_its_own(rig: LocalRig, args: dict[str, Any]) -> None:
    """說明寫的預設值是空字串，模型照填也是「省略」."""
    rig.bridge.accept_report(1, _report(Mine="files", Secret="files"))
    await _pick(rig, "Mine")
    roots = [{"name": "Mine", "access": "write"}, {"name": "Secret", "access": "write"}]
    _helper_does(rig, "list", roots=roots)
    said = await _files(rig, "list", **args)
    assert json.loads(said.removeprefix(LOCAL_DATA_NOTICE)) == {"roots": roots[:1]}
    assert [job.args for job in rig.helper.named("list")] == [{}]
    assert "not_found" in await _files(rig, "read", path="")


@pytest.mark.parametrize("version", ["0.18.0", "0.18.99", "0.19", "dev"])
async def test_a_folder_that_runs_programs_is_for_the_other_tool(
    rig: LocalRig, version: str
) -> None:
    """舊的小幫手看不到它，看不懂的版本也當成看不到：不送過去問."""
    await _helper_is(rig, version)
    rig.bridge.accept_report(1, _report(Mine="files", Build="runs"))
    await _pick(rig, "Mine", "Build")
    for action, more in (("read", {}), ("list", {}), ("create_folder", {})):
        said = await _files(rig, action, path="Build/a.txt", **more)
        assert "so only local_terminal can read it" in said
        assert '"open_folders": ["Mine"]' in said
    assert rig.helper.jobs == []
    assert files_state(ASKER) == AVAILABILITY_OFFERED


@pytest.mark.parametrize("version", ["0.19.0", "0.20.1", "1.0.0"])
async def test_a_folder_that_runs_programs_can_be_looked_at(rig: LocalRig, version: str) -> None:
    await _helper_is(rig, version)
    rig.bridge.accept_report(1, _report(Mine="files", Build="runs", Secret="runs", Off="paused"))
    await _pick(rig, "Mine", "Build", "Off")
    _helper_does(rig, "read", text="inside", size=6)
    _helper_does(rig, "list", entries=[], truncated=False, omitted=0)
    assert '"text": "inside"' in await _files(rig, "read", path="build/a.txt")
    assert '"entries": []' in await _files(rig, "list", path="Build", depth=2)
    assert [job.action for job in rig.helper.jobs] == ["read", "list"]
    # 不是它的、暫停中的照舊
    said = await _files(rig, "read", path="Secret/a.txt")
    assert extract_error_class(said) == "resource_not_found"
    assert '"open_folders": ["Mine", "Build", "Off"]' in said
    assert "folder_paused" in await _files(rig, "read", path="Off/a.txt")
    assert len(rig.helper.jobs) == 2


@pytest.mark.parametrize(
    ("action", "args"),
    [
        ("create_folder", {"path": "Build/new"}),
        ("create_file", {"path": "Build/a.txt", "content": "x"}),
        ("propose", {"items": [{"op": "delete", "path": "Build/a"}], "reason": "r"}),
        (
            "propose",
            {"items": [{"op": "move", "path": "Mine/a", "to": "Build/a"}], "reason": "r"},
        ),
    ],
)
async def test_looking_at_a_program_folder_does_not_mean_changing_it(
    rig: LocalRig, action: str, args: dict[str, Any]
) -> None:
    """不送給小幫手，也不出現核准卡；說得出要改用哪一個工具."""
    await _helper_is(rig, "0.19.0")
    rig.bridge.accept_report(1, _report(Mine="files", Build="runs"))
    await _pick(rig, "Mine", "Build")
    said = await _files(rig, action, **args)
    assert extract_error_class(said) == "permission_denied"
    assert "folder_view_only" in said
    assert "local_terminal" in said
    assert "start a lease" in said  # 沒有租約時，這一輪沒有 local_terminal
    if action == "propose":
        assert "folder_view_only" in str(await _preview(rig, args))
    assert rig.helper.jobs == []
    # 名單外的那一種錯，也不會叫它去改一個只能看的
    said = await _files(rig, "create_folder", path="Nope/new")
    assert '"open_folders": ["Mine"]' in said


async def test_a_program_folder_taken_away_while_it_is_read(rig: LocalRig) -> None:
    await _helper_is(rig, "0.19.0")
    rig.bridge.accept_report(1, _report(Build="runs"))
    await _pick(rig, "Build")

    async def read(_job: Any) -> LocalJobResult:
        await rig.souls.drop(PERSON, folder_key("Disk/Build"), None)
        return LocalJobResult(status="ok", data={"text": "inside", "size": 6})

    rig.helper.on["read"] = read
    assert "inside" not in await _files(rig, "read", path="Build/a.txt")
    assert len(rig.helper.jobs) == 1


async def test_a_soul_with_no_folder_is_told_who_can_change_that(rig: LocalRig) -> None:
    rig.bridge.accept_report(1, _report(Secret="files"))
    said = await _files(rig, "list")
    assert extract_error_class(said) == "permission_denied"
    assert "本機小幫手" in said
    assert "Secret" not in said


@pytest.mark.parametrize(
    ("folders", "omitted", "word"),
    [
        ({"Secret": "files"}, 0, "tick this soul"),
        ({"Mine": "runs"}, 0, "local_terminal"),
        ({}, 1, "main window"),
        ({}, 0, "No folder is open"),
    ],
)
async def test_why_there_is_no_folder_for_files(
    rig: LocalRig, folders: dict[str, str], omitted: int, word: str
) -> None:
    rig.bridge.accept_report(1, _report(omitted=omitted, **folders))
    await _pick(rig, "Mine")
    said = await _files(rig, "list")
    assert extract_error_class(said) == "permission_denied"
    assert word in said


async def test_a_paused_folder_for_files_sends_the_user_to_the_helper(rig: LocalRig) -> None:
    """小幫手只會說「不是使用者開放的」，聽起來像要重新開放，那沒有用."""
    rig.bridge.accept_report(1, _report(Mine="files", Two="files paused"))
    await _pick(rig, "Mine", "Two")
    assert "folder_paused" in await _files(rig, "read", path="Two/a.txt")
    assert rig.helper.jobs == []


async def test_a_pass_ends_with_the_pairing(rig: LocalRig, monkeypatch: pytest.MonkeyPatch) -> None:
    """換人配對、解除配對的那一刻名單可能還沒清掉：舊的通行證也不能用."""
    may_use = FolderPass(ASKER, (folder_key(PLACE),))
    assert may_use() is MayUse.YES
    for now in (SimpleNamespace(human_id="someone-else"), None):
        store = SimpleNamespace(current=lambda now=now: now)
        monkeypatch.setattr(access_module, "get_local_pairing_store", lambda store=store: store)
        assert may_use() is MayUse.NO


async def test_work_is_not_sent_when_the_folder_went_away_on_the_way(rig: LocalRig) -> None:
    """查過之後、送出之前被拿掉：不進佇列，小幫手不會跳視窗."""
    may_use = FolderPass(ASKER, (folder_key(PLACE),))
    await rig.souls.drop(PERSON, folder_key(PLACE), None)
    result = await rig.bridge.submit("read", {"path": FOLDER}, SOUL.agent_id, guard=may_use)
    assert (result.status, result.code) == ("error", "folder_taken")
    assert rig.helper.jobs == []


@pytest.mark.parametrize(
    ("action", "args"),
    [
        ("read", {"path": "Mine/a.txt"}),
        ("propose", {"items": [{"op": "delete", "path": "Mine/a"}], "reason": "r"}),
        ("propose", {"items": [{"op": "move", "path": "Mine/a", "to": "Two/a"}], "reason": "r"}),
    ],
)
async def test_taking_the_folder_away_calls_waiting_work_back(
    rig: LocalRig, action: str, args: dict[str, Any]
) -> None:
    rig.bridge.accept_report(1, _report(Mine="files", Two="files"))
    await _pick(rig, "Mine", "Two")
    rig.helper.on[action] = lambda _job: None  # 人還沒按
    waiting = asyncio.create_task(_files(rig, action, **args))
    while not rig.helper.named(action):
        await asyncio.sleep(0.01)
    gone = "Two" if "Two" in str(args) else "Mine"
    await rig.souls.drop(PERSON, folder_key(f"Disk/{gone}"), [SOUL.agent_id])
    # 名單先改、還沒叫回來的那一刻人剛好按了核准：也不做
    job = rig.helper.named(action)[0].id
    done = rig.bridge.confirm(job, 1)
    if done:  # 做了就給結果，不然收尾會一直等它
        rig.bridge.deliver(job, 1, LocalJobResult(status="ok", data={}))
    assert not done
    rig.bridge.withdraw_refused()
    said = await asyncio.wait_for(waiting, 2)
    assert "no longer lets this soul use that folder" in said


# --- 跑程式 ---


async def test_a_program_runs_only_where_the_soul_may(rig: LocalRig) -> None:
    rig.bridge.accept_report(1, _report(Mine="runs", Secret="runs"))
    await _pick(rig, "Mine")
    said = await rig.run(folder="Secret")
    assert extract_error_class(said) == "resource_not_found"
    assert json.loads(said.removeprefix("❌ "))["open_folders"] == ["Mine"]
    assert rig.helper.named("run") == []
    assert "exit code 0" in await rig.run(folder="mine")
    assert [job.args["path"] for job in rig.helper.named("run")] == ["Disk/Mine"]


async def test_a_soul_nobody_picked_is_told_so(rig: LocalRig) -> None:
    await rig.souls.drop(PERSON, folder_key(PLACE), None)
    said = await rig.run()
    assert "folder_not_chosen" in said
    assert rig.helper.named("run") == []


async def test_a_paused_folder_is_said_to_be_paused(rig: LocalRig) -> None:
    rig.bridge.accept_report(1, _report(Mine="paused", Other="runs"))
    await _pick(rig, "Mine")
    assert "main window" in await rig.run(folder="Mine")  # 一個能用的都沒有
    await _pick(rig, "Other")
    said = await rig.run(folder="mine")
    assert extract_error_class(said) == "permission_denied"
    assert "paused" in said
    assert "picks which souls" not in said
    assert rig.helper.named("run") == []


def _says_it_was_taken_away(said: str) -> None:
    assert extract_error_class(said) == "permission_denied"
    assert json.loads(said.removeprefix("❌ "))["reason"] == "folder_taken"
    assert "no longer lets this soul use that folder" in said


async def test_taken_away_right_before_it_starts(rig: LocalRig) -> None:
    rig.helper.before_confirm = lambda: rig.souls.drop(PERSON, folder_key(PLACE), None)
    _says_it_was_taken_away(await rig.run())
    assert rig.helper.answers == [False]


async def test_taken_away_while_the_window_waits_for_a_person(rig: LocalRig) -> None:
    """等人按的指令收回來；不是人說「不」."""
    rig.helper.on["run"] = lambda _job: None
    waiting = asyncio.create_task(rig.run())
    while not rig.helper.named("run"):
        await asyncio.sleep(0.01)
    await rig.souls.drop(PERSON, folder_key(PLACE), None)
    rig.bridge.withdraw_refused()
    _says_it_was_taken_away(await asyncio.wait_for(waiting, 2))
    answers = execution_module.answers_of(rig.ctx)
    assert answers is not None
    assert not answers.refused  # 記成拒絕的話，這一輪剩下的都要人按
    await rig.souls.add(PERSON, folder_key(PLACE), FOLDER, [SOUL.agent_id])
    del rig.helper.on["run"]
    assert "exit code 0" in await rig.run()


def test_every_reason_not_to_start_has_words() -> None:
    reasons = {
        execution_module.GONE, execution_module.CHANGED, execution_module.TOO_MANY,
        execution_module.WHY_REFUSED, execution_module.WHY_SPOKE, "folder_taken",
        "folder_unclear", execution_module.NETWORK_UNCLEAR,
    }  # fmt: skip
    assert set(_NOT_STARTED) == reasons


async def test_output_that_arrives_after_it_was_taken_away_is_kept_back(rig: LocalRig) -> None:
    """問到一半拿掉的：剛開始跑的那次、之後看輸出的那次都一樣."""
    program = rig.helper.program
    program.running, program.output = True, b"secret\n"

    async def answer_late(job: Any) -> LocalJobResult:
        await rig.souls.drop(PERSON, folder_key(PLACE), None)
        return rig.helper.output_of(program, job.args["start"])

    rig.helper.on["run_output"] = answer_late
    said = await rig.run()
    assert "secret" not in said
    _says_it_was_taken_away(said)
    await rig.souls.add(PERSON, folder_key(PLACE), FOLDER, [SOUL.agent_id])
    said = await rig.call({"action": "result", "run": "run-1"})
    assert "secret" not in said
    _says_it_was_taken_away(said)


async def test_after_it_was_taken_away_only_stopping_is_left(rig: LocalRig) -> None:
    rig.helper.program.running, rig.helper.program.output = True, b"secret\n"
    assert "still running" in await rig.run()
    await rig.souls.drop(PERSON, folder_key(PLACE), [SOUL.agent_id])
    asked = len(rig.helper.named("run_output"))
    said = await rig.call({"action": "result", "run": "run-1"})
    assert "folder_taken" in said
    assert "secret" not in said
    assert len(rig.helper.named("run_output")) == asked  # 不用等小幫手就知道不給看
    assert "confirmed" in await rig.call({"action": "stop", "run": "run-1"})


async def _stop_refused(rig: LocalRig, *souls: str, folder: str = FOLDER) -> int:
    gone = FolderGone(frozenset({folder.casefold()}), frozenset(souls))
    runs = execution_module.get_local_runs()
    stopping, unclear = runs.stop_refused(PERSON, 1, [gone], Seen())
    assert not unclear
    return await runs.still_stopping(stopping)


async def test_what_it_left_running_there_is_stopped(rig: LocalRig) -> None:
    rig.helper.program.running = True
    assert "still running" in await rig.run()
    assert await _stop_refused(rig, SOUL.agent_id) == 0
    assert rig.helper.named("run_stop") == []  # 名單沒變：不停
    await rig.souls.drop(PERSON, folder_key(PLACE), [SOUL.agent_id])
    assert await _stop_refused(rig, SOUL.agent_id) == 0
    assert [job.args["run"] for job in rig.helper.named("run_stop")] == ["run-1"]
    assert not rig.helper.program.running


async def test_what_touka_forgot_is_stopped_from_the_report(rig: LocalRig) -> None:
    """Touka 重開過：只有小幫手的回報說得出誰在哪個資料夾跑."""
    rows = [
        run_row("j1", "r1", soul=SOUL.agent_id, folder=FOLDER.upper()),
        run_row("j2", "r2", soul=SOUL.agent_id, folder="Elsewhere"),
        run_row("j3", "r3", soul="Someone"),
    ]
    rig.bridge.accept_run_report(1, run_report(running=rows))
    assert await _stop_refused(rig, SOUL.agent_id) == 0
    assert [job.args["run"] for job in rig.helper.named("run_stop")] == ["r1"]


async def test_what_touka_took_for_ended_is_stopped_too(rig: LocalRig) -> None:
    """Touka 記得它、但以為停了；小幫手說還在跑."""
    rig.helper.program.running = True
    assert "still running" in await rig.run()
    run = next(iter(execution_module.get_local_runs()._runs.values()))
    run.finished, run.stopping = True, asyncio.Event()  # 以前叫停沒送成就放棄了
    run.stopping.set()
    await rig.souls.drop(PERSON, folder_key(PLACE), [SOUL.agent_id])
    assert await _stop_refused(rig, SOUL.agent_id) == 0
    assert rig.helper.named("run_stop") == []  # 回報沒說它在跑
    rows = [run_row(run.job, run.id, soul=SOUL.agent_id)]
    rig.bridge.accept_run_report(1, run_report(running=rows))
    assert await _stop_refused(rig, SOUL.agent_id) == 0
    assert [job.args["run"] for job in rig.helper.named("run_stop")] == [run.id]


async def test_a_stop_that_does_not_arrive_is_sent_again(rig: LocalRig) -> None:
    """Touka 以為停了的那一個也一樣：畫面說會再送，就真的要送."""
    rig.helper.program.running = True
    assert "still running" in await rig.run()
    run = next(iter(execution_module.get_local_runs()._runs.values()))
    run.finished, run.stopping = True, asyncio.Event()
    run.stopping.set()
    await rig.souls.drop(PERSON, folder_key(PLACE), [SOUL.agent_id])
    rows = [run_row(run.job, run.id, soul=SOUL.agent_id)]
    rig.bridge.accept_run_report(1, run_report(running=rows))
    rig.helper.on["run_stop"] = lambda _job: LocalJobResult(status="error", code="helper_busy")
    assert await _stop_refused(rig, SOUL.agent_id) == 1
    del rig.helper.on["run_stop"]
    async with asyncio.timeout(2):
        while not run.stopped:
            await asyncio.sleep(0.01)
    assert not rig.helper.program.running


async def test_only_what_the_soul_may_not_use_is_stopped_and_counted_once(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("src.services.local_runs.PAGE_STOP_WAIT_SECONDS", 0.05)
    rig.helper.program.running = True
    assert "still running" in await rig.run()
    run = next(iter(execution_module.get_local_runs()._runs.values()))
    rows = [run_row(run.job, run.id, soul=SOUL.agent_id)]
    rig.bridge.accept_run_report(1, run_report(running=rows))
    run.finished = True  # Touka 以為停了，但它還能用那個資料夾
    assert await _stop_refused(rig, SOUL.agent_id) == 0
    assert rig.helper.named("run_stop") == []
    run.finished = False
    await rig.souls.drop(PERSON, folder_key(PLACE), [SOUL.agent_id])
    rig.helper.on["run_stop"] = lambda _job: None  # 小幫手沒有回
    assert await _stop_refused(rig, SOUL.agent_id) == 1  # 紀錄和回報說的是同一個


async def test_the_page_hears_what_has_not_stopped(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("src.services.local_runs.PAGE_STOP_WAIT_SECONDS", 0.05)
    rig.helper.on["run_stop"] = lambda _job: None  # 小幫手沒有回
    rows = [run_row("j1", "r1", soul=SOUL.agent_id)]
    rig.bridge.accept_run_report(1, run_report(running=rows))
    assert await _stop_refused(rig, SOUL.agent_id) == 1


async def test_a_report_without_names_is_not_needed_to_stay_shut(rig: LocalRig) -> None:
    """名單上沒有挑的，回報怎麼寫都不能用."""
    rig.bridge.accept_report(1, folder_report("Games2").model_copy(update={"revision": 9}))
    assert "folder_not_chosen" in await rig.run(folder="Games2")
    assert rig.helper.named("run") == []
