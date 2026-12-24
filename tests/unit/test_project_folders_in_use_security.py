"""專案選的電腦資料夾給誰用（ADR-0378）：專案主人自己的專案對話才有，資料庫忙的時候不猜.

真的資料庫、名單、通道，假的小幫手。只看名單的在 ``test_local_folder_access_security.py``。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import TYPE_CHECKING, Any

import pytest
from src.core.exceptions import ErrorCode, ToukaException
from src.models.identity import AgentIdentity
from src.models.local_bridge import LocalFolderReport, LocalJobResult
from src.services import local_execution as execution_module
from src.services import local_folder_access as access_module
from src.services import tool_previews as preview_module
from src.services.local_execution import StartCheck
from src.services.local_folder_access import (
    FolderPass,
    Seen,
    Source,
    files_state,
    folders_for,
    programs_state,
)
from src.services.local_folder_souls import folder_key
from src.services.resource_manager import resource_manager
from src.tools.builtin import local_helper as files_module
from src.tools.builtin.local_helper import LOCAL_DATA_NOTICE, local_files
from src.utils import async_db, project_folders_db, soul_io
from src.utils.async_db import PLACEHOLDER_PROJECT_ID, get_async_db, init_db_async
from src.utils.local_bridge_gate import (
    AVAILABILITY_NOT_CHOSEN,
    AVAILABILITY_OFFERED,
    LOCAL_TALK_KEY,
    Asker,
    LocalTalk,
    MayUse,
    Whose,
    asker_of,
)

from tests.support.hook_wiring import SOUL
from tests.support.local_turn import FOLDER, PERSON, PLACE, SESSION, place_of
from tests.support.project_in_use import (
    ASKER,
    PROJECT,
    add_chat,
    add_project,
    busy_database,
    cannot_look,
    change,
    project_rig,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from tests.support.local_turn import LocalRig

PASS = FolderPass(ASKER, (folder_key(PLACE),))


@pytest.fixture
async def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[LocalRig]:
    async with project_rig(tmp_path, monkeypatch) as made:
        for module in (files_module, preview_module):
            for name in ("get_local_bridge", "get_local_pairing_store"):
                monkeypatch.setattr(module, name, made.wiring[name])
            monkeypatch.setattr(module, "has_another_owner", lambda *_who: False)
        yield made


def _report(rig: LocalRig, revision: int = 2, **kinds: str) -> None:
    folders = [
        {"name": name, "path": place_of(name), "writable": True, "usable": True,
         "executable": kind == "runs"}
        for name, kind in kinds.items()
    ]  # fmt: skip
    rig.bridge.accept_report(
        1,
        LocalFolderReport(
            protocol=5, instance="I" * 22, revision=revision, exposed=False, omitted=0,
            folders=folders,
        ),
    )  # fmt: skip


async def _files(rig: LocalRig, action: str, **args: Any) -> str:
    return await local_files(action=action, _ctx=rig.ctx, model=SOUL.agent_id, **args)


def _reason(said: str) -> str:
    return json.loads(said.removeprefix("❌ "))["reason"]


# --- 誰能用 ---


async def test_the_projects_folder_is_for_its_own_conversations(rig: LocalRig) -> None:
    assert PASS() is MayUse.YES
    assert FolderPass(Asker(PERSON, SOUL.agent_id), PASS.keys)() is MayUse.NO  # 不是專案對話
    assert FolderPass(Asker("someone", SOUL.agent_id, SESSION), PASS.keys)() is MayUse.NO
    assert FolderPass(ASKER, (*PASS.keys, folder_key("Disk/else")))() is MayUse.NO
    assert FolderPass(ASKER, ())() is MayUse.NO
    await add_chat("other", None)
    assert FolderPass(Asker(PERSON, SOUL.agent_id, "other"), PASS.keys)() is MayUse.NO


_GAMES = "UPDATE project_local_folders SET "


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE user_sessions SET owner_user_id = 'someone'",
        "UPDATE user_sessions SET owner_user_id = NULL",
        "UPDATE user_sessions SET project_id = NULL",
        "UPDATE user_sessions SET project_id = 'gone'",
        "DELETE FROM user_sessions",
        "UPDATE projects SET owner_user_id = 'someone'",
        "UPDATE projects SET owner_user_id = NULL",
        "UPDATE projects SET root_path = 'Disk/both'",  # 兩邊都有值：要人重新選
        "DELETE FROM projects",
        "DELETE FROM project_local_folders",
        _GAMES + "person = 'someone'",
        _GAMES + "folders = '[]', main = NULL",
        _GAMES + "folders = 'not json'",
        _GAMES + "main = 'x'",
    ],
)
async def test_every_condition_is_needed(rig: LocalRig, sql: str) -> None:
    await change(sql)
    assert PASS() is MayUse.NO


async def test_the_placeholder_is_never_a_project(rig: LocalRig) -> None:
    await add_project(PLACEHOLDER_PROJECT_ID, FOLDER)
    await add_chat(SESSION, PLACEHOLDER_PROJECT_ID)
    assert PASS() is MayUse.NO


async def test_a_deleted_or_shared_soul_cannot_use_it(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(access_module, "souls_of_others", lambda _who: frozenset({SOUL.agent_id}))
    assert PASS() is MayUse.NO
    monkeypatch.setattr(access_module, "souls_of_others", lambda _who: frozenset())
    assert PASS() is MayUse.YES
    monkeypatch.setattr(soul_io, "list_soul_ids", lambda: ["AnotherSoul"])
    assert PASS() is MayUse.NO


async def test_both_kinds_add_up_and_the_projects_come_first(rig: LocalRig) -> None:
    _report(rig, Mine="files", Both="files", Games="files", Else="files")
    await add_project(PROJECT, "Both", "Games", main="Games")
    for name in ("Mine", "Both"):
        await rig.souls.add(PERSON, folder_key(place_of(name)), name, [SOUL.agent_id])
    keys = tuple(folder_key(place_of(one)) for one in ("Mine", "Both", "Games"))
    assert FolderPass(ASKER, keys)() is MayUse.YES
    mine = folders_for(ASKER)
    assert mine is not None
    assert not mine.unsure
    assert [(one.name, source) for one, source in mine.folders] == [
        ("Games", Source.PROJECT_MAIN), ("Both", Source.PROJECT), ("Mine", Source.OWN),
    ]  # fmt: skip
    elsewhere = folders_for(Asker(PERSON, SOUL.agent_id))
    assert elsewhere is not None
    assert [one.name for one in elsewhere.entries] == ["Mine", "Both"]


# --- 讀不到就是不知道 ---


@pytest.fixture(
    params=["busy", "no_file", "no_index", "no_table", "restoring", "accounts", "souls", "list"]
)
async def unread(
    request: pytest.FixtureRequest, rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[str]:
    """各讀錯一種."""

    def broken(*_args: Any) -> Any:
        raise OSError

    if request.param == "busy":
        async with busy_database():
            yield request.param
        return
    if request.param == "no_file":
        gone = async_db.get_db_path().parent / "missing.db"
        monkeypatch.setattr(async_db, "get_db_path", lambda: gone)
    elif request.param == "no_index":
        await change("DROP INDEX idx_user_sessions_place")
    elif request.param == "no_table":
        await change("DROP TABLE project_local_folders")
    elif request.param == "restoring":
        real, marker = async_db.sqlite3.connect, async_db.get_restore_pending_path()

        def connect(*args: Any, **kwargs: Any) -> Any:  # 讀到一半才開始還原
            resource_manager.write_file_text(marker, "1")
            return real(*args, **kwargs)

        monkeypatch.setattr(async_db.sqlite3, "connect", connect)
    elif request.param == "accounts":
        monkeypatch.setattr(access_module, "souls_of_others", broken)
    elif request.param == "souls":
        monkeypatch.setattr(soul_io, "list_soul_ids", broken)
    else:
        monkeypatch.setattr(access_module, "conversation_project", lambda _one: None)
        monkeypatch.setattr(type(rig.souls), "_load", broken)
    yield request.param
    async_db.get_restore_pending_path().unlink(missing_ok=True)


async def test_what_cannot_be_read_is_not_a_no(rig: LocalRig, unread: str) -> None:
    assert PASS() is MayUse.UNKNOWN
    mine = folders_for(ASKER)
    assert mine is not None
    assert (mine.folders, mine.unsure) == ([], True)
    assert programs_state(ASKER) == files_state(ASKER) == AVAILABILITY_OFFERED  # 執行時再查


async def test_the_users_own_list_needs_no_database(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await rig.souls.add(PERSON, folder_key(PLACE), FOLDER, [SOUL.agent_id])
    asked: list[str] = []
    with monkeypatch.context() as patch:
        patch.setattr(access_module, "conversation_project", asked.append)
        assert PASS() is MayUse.YES
    assert asked == []
    with cannot_look(monkeypatch):
        assert PASS() is MayUse.YES
        assert "exit code 0" in await rig.run()
        # 要兩個、只有一個在名單上：另一個不知道
        assert FolderPass(ASKER, (*PASS.keys, folder_key("Disk/else")))() is MayUse.UNKNOWN
    assert FolderPass(ASKER, (*PASS.keys, folder_key("Disk/else")))() is MayUse.NO


async def test_a_conversation_of_no_project_does_not_ask_the_database(rig: LocalRig) -> None:
    async with busy_database():
        assert FolderPass(Asker(PERSON, SOUL.agent_id), PASS.keys)() is MayUse.NO
        assert programs_state(Asker(PERSON, SOUL.agent_id)) == AVAILABILITY_NOT_CHOSEN


async def test_a_busy_database_does_not_hold_up_the_loop(rig: LocalRig) -> None:
    async with busy_database():
        started = time.perf_counter()
        for _ in range(20):
            assert PASS() is MayUse.UNKNOWN
        assert time.perf_counter() - started < 1


async def test_one_look_reads_each_conversation_once(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add_chat("second", PROJECT)
    asked: list[str] = []

    def counted(session: str) -> Any:
        asked.append(session)
        return async_db.conversation_project(session)

    monkeypatch.setattr(access_module, "conversation_project", counted)
    seen = Seen()
    second = FolderPass(Asker(PERSON, SOUL.agent_id, "second"), PASS.keys)
    assert {one(seen) for one in [PASS, second] * 25} == {MayUse.YES}
    assert asked == [SESSION, "second"]
    await change("DELETE FROM project_local_folders")
    assert PASS(seen) is MayUse.YES  # 同一次看到的都一樣
    assert PASS() is MayUse.NO  # 下一次就重讀


async def test_the_whole_conversation_is_not_read(rig: LocalRig) -> None:
    """對話內容和要的那幾欄在同一列；只能走蓋得住這幾欄的索引."""
    async with get_async_db() as db:
        plan = await db.execute(f"EXPLAIN QUERY PLAN {project_folders_db.OF_CONVERSATION}", ("s",))
        steps = " ".join(str(row["detail"]) for row in await plan.fetchall())
    assert "USING COVERING INDEX idx_user_sessions_place" in steps


async def test_an_old_database_gets_the_index_after_its_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(async_db, "get_db_path", lambda: tmp_path / "old.db")
    await init_db_async()
    await change("DROP INDEX idx_user_sessions_place")
    for column in ("project_id", "owner_user_id"):
        await change(f"ALTER TABLE user_sessions DROP COLUMN {column}")
    await init_db_async()
    assert async_db.conversation_project("nothing") is None


# --- 誰在問 ---


def test_the_three_answers_are_not_a_yes_or_no() -> None:
    for answer in MayUse:
        with pytest.raises(TypeError):
            bool(answer)


@pytest.mark.parametrize("whose", list(Whose))
@pytest.mark.parametrize("web", [True, False])
def test_only_his_own_conversation_on_the_web_counts(whose: Whose, web: bool) -> None:
    ctx = {"identity": SOUL, LOCAL_TALK_KEY: LocalTalk(SESSION, whose, web), "session_id": "x"}
    asked = asker_of(ctx, PERSON)
    expected = SESSION if whose is Whose.OWN and web else ""
    assert asked == Asker(PERSON, SOUL.agent_id, expected)
    assert asker_of({**ctx, LOCAL_TALK_KEY: None}, PERSON).conversation == ""


# --- 看檔案、跑程式 ---


async def test_a_program_runs_in_the_projects_folder(rig: LocalRig) -> None:
    assert "exit code 0" in await rig.run()
    rig.ctx[LOCAL_TALK_KEY] = LocalTalk("other", Whose.OWN, web=True)
    await add_chat("other", None)
    refusals = [await rig.run(), await _files(rig, "list")]
    for said in refusals:  # 兩個工具都說得出：勾它，或把資料夾加進這段對話的專案
        assert _reason(said) == "folder_not_chosen"
        assert "add that folder to this conversation's project" in said
    assert len(rig.helper.named("run")) == 1


async def test_files_in_the_projects_folder_can_be_read(rig: LocalRig) -> None:
    _report(rig, Games="files", Secret="files")
    rig.helper.on["read"] = lambda _job: LocalJobResult(status="ok", data={"text": "hello"})
    assert "hello" in await _files(rig, "read", path="Games/a.txt")
    assert "not_found" in await _files(rig, "read", path="Secret/a.txt")
    assert len(rig.helper.named("read")) == 1


async def test_a_short_wait_for_the_database_goes_unnoticed(rig: LocalRig) -> None:
    async def for_a_moment() -> None:
        async with busy_database():
            locked.set()
            await asyncio.sleep(0.05)

    for ask in (rig.run, lambda: _files(rig, "read", path="Games/a.txt")):
        locked = asyncio.Event()
        moment = asyncio.create_task(for_a_moment())
        await locked.wait()
        assert "folder_unclear" not in await ask()
        await moment
        _report(rig, Games="files")
        rig.helper.on["read"] = lambda _job: LocalJobResult(status="ok", data={"text": "hello"})
    assert [job.action for job in rig.helper.jobs if job.action in {"run", "read"}] == [
        "run", "read",
    ]  # fmt: skip


async def test_when_it_cannot_be_checked_nothing_is_done_and_nobody_said_no(rig: LocalRig) -> None:
    """記成拒絕的話，這一輪剩下的每個指令都要人按."""
    async with busy_database():
        said = await rig.run()
    assert _reason(said) == "folder_unclear"
    assert "in a moment" in said
    assert rig.helper.named("run") == []
    answers = execution_module.answers_of(rig.ctx)
    assert answers is not None
    assert not answers.refused
    assert "exit code 0" in await rig.run()


async def test_files_are_not_called_missing_while_it_cannot_be_checked(rig: LocalRig) -> None:
    _report(rig, Games="files")
    async with busy_database():
        assert _reason(await _files(rig, "read", path="Games/a.txt")) == "folder_unclear"
        rig.helper.on["list"] = lambda _job: LocalJobResult(
            status="ok", data={"roots": [{"name": "Games", "access": "write"}]}
        )
        said = await _files(rig, "list")
    told = json.loads(said.removeprefix(LOCAL_DATA_NOTICE))
    assert told == {"roots": [], "may_be_incomplete": True}
    told = json.loads((await _files(rig, "list")).removeprefix(LOCAL_DATA_NOTICE))
    assert told == {"roots": [{"name": "Games", "access": "write"}]}


@pytest.mark.parametrize(("times", "ran"), [(1, True), (2, True), (9, False)])
async def test_a_busy_moment_does_not_waste_his_approval(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch, times: int, ran: bool
) -> None:
    """最後那一眼剛好讀不到：帳號和依據一起從頭再問，不是把人剛按的核准作廢；一直讀不到就不跑."""
    read_account = StartCheck._account_now
    asked: list[int] = []
    busy: list[int] = []

    def reading(self: Any) -> str | None:
        asked.append(1)
        busy[:] = [1] if len(asked) <= times else []  # 讀完帳號、再問依據的那一刻才忙
        return read_account(self)

    def project_of(session: str) -> Any:
        if busy:
            if ran:
                busy.clear()
            raise OSError
        return async_db.conversation_project(session)

    monkeypatch.setattr(StartCheck, "_account_now", reading)
    monkeypatch.setattr(access_module, "conversation_project", project_of)
    said = await rig.run()
    assert rig.helper.answers == [ran]
    assert len(asked) == (times + 1 if ran else execution_module.LAST_LOOKS)
    assert ("exit code 0" in said) is ran
    assert ran or _reason(said) == "folder_unclear"


async def test_the_last_look_waits_a_little_for_the_database(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """開跑前剛好忙一下：每一眼都會稍等再問，不是連問幾次就把人按的核准作廢."""
    left: list[int] = []

    def project_of(session: str) -> Any:
        if left:
            left.pop()
            raise OSError
        return async_db.conversation_project(session)

    async def busy_for_a_while() -> None:
        # 不等的話，從頭問幾次加上最後一次就用完了
        left[:] = [1] * (execution_module.LAST_LOOKS + 2)

    monkeypatch.setattr(access_module, "conversation_project", project_of)
    rig.helper.before_confirm = busy_for_a_while
    assert "exit code 0" in await rig.run()
    assert rig.helper.answers == [True]


@pytest.mark.parametrize("busy", [True, False])
async def test_the_last_look_before_it_starts(rig: LocalRig, busy: bool) -> None:
    """按了核准、要開跑的那一刻：專案把它拿掉了是不要；查不到是稍後再試，兩種都沒有跑."""
    lock = busy_database()

    async def meanwhile() -> None:
        await (lock.__aenter__() if busy else change("DELETE FROM project_local_folders"))

    rig.helper.before_confirm = meanwhile
    try:
        said = await rig.run()
    finally:
        if busy:
            await lock.__aexit__(None, None, None)
    assert _reason(said) == ("folder_unclear" if busy else "folder_taken")
    assert rig.helper.answers == [False]
    answers = execution_module.answers_of(rig.ctx)
    assert answers is not None
    assert not answers.refused


async def test_output_is_kept_back_but_the_program_goes_on(
    rig: LocalRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.helper.program.running, rig.helper.program.output = True, b"secret\n"
    assert "still running" in await rig.run()
    with cannot_look(monkeypatch):
        said = await rig.call({"action": "result", "run": "run-1"})
    assert _reason(said) == "folder_unclear"
    assert "secret" not in said
    assert "Run run-1 has started" in said
    assert "stops the program" not in said
    assert "Do not send the command again" in said
    assert "secret" in await rig.call({"action": "result", "run": "run-1"})
    await change("DELETE FROM project_local_folders")
    said = await rig.call({"action": "result", "run": "run-1"})
    assert _reason(said) == "folder_taken"


async def test_the_conversation_moving_away_ends_it(rig: LocalRig) -> None:
    _report(rig, Games="files")

    async def answer_late(_job: Any) -> LocalJobResult:
        await add_chat(SESSION, None)
        return LocalJobResult(status="ok", data={"text": "secret"})

    rig.helper.on["read"] = answer_late
    said = await _files(rig, "read", path="Games/a.txt")
    assert "secret" not in said
    assert _reason(said) == "folder_taken"


async def test_a_missing_marker_file_does_not_matter(rig: LocalRig) -> None:
    resource_manager.write_file_text(async_db.get_restore_pending_path(), "1")
    try:
        with pytest.raises(ToukaException) as stopped:
            async_db.conversation_project("no such conversation")
        assert stopped.value.code == ErrorCode.SYSTEM_RESTORE_IN_PROGRESS
    finally:
        async_db.get_restore_pending_path().unlink()


def test_no_human_can_be_the_soul() -> None:
    person = AgentIdentity.for_role(PERSON, "admin", is_human=True)
    ctx = {"identity": person, LOCAL_TALK_KEY: LocalTalk(SESSION, Whose.OWN, web=True)}
    assert asker_of(ctx, PERSON).soul == PERSON
