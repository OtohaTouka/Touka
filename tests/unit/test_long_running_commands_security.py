"""指令可以跑 10 分鐘到 8 小時，所以狀態改變時要真的停掉（ADR-0363 第 2 節）.

- 每個入口停對的人：刪專案、換資料夾、刪對話、停權／刪除帳號、登出所有地方、登入卡重用、改密碼、
  靈魂換主人、系統還原；都是先改好狀態再停，被拒絕的請求什麼都不停。
- 停完才登記的行程也跑不起來：開行程的途中才叫停，登記之後那一次比對會收掉它。
- 時間上限、同時數、結果不淘汰還在跑的、輸出只留頭尾、即時輸出合併送、一行再長也不出錯。

行程換成替身（不啟動真的 shell）；data 根換到 ``zone_data_root``；不打網路。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
import src.routers.terminal as terminal_router
from src.adapters.schemas import OpenAIChatRequest
from src.core.exceptions import ToukaException
from src.models.context import PipelineContext
from src.models.identity import AgentIdentity
from src.routers import proxy as proxy_router
from src.routers import system as system_router
from src.routers import ui_sessions
from src.services import command_ownership, identity_router
from src.services.auth_service import AuthService
from src.services.isolation import project_binding
from src.services.isolation.executor_session import PROJECT_ROOT_NAME
from src.services.isolation.project_space import ProjectScope
from src.services.process_registry import process_registry
from src.services.running_commands import (
    RUNS_FOR_KEY,
    TURN_MARK_KEY,
    command_owner,
    folder_scope,
    project_scope,
    running_commands,
    session_scope,
    soul_scope,
    unattended_scope,
    user_scope,
)
from src.services.user_service import UserService
from src.tools import subagent_tools, terminal
from src.utils import command_limits
from src.utils.async_db import get_async_db, init_db_async, session_service
from src.utils.command_output_buffer import LIVE_MAX_CHARS, MAX_SAVED_OUTPUT_BYTES, CommandOutput
from src.utils.presence import PARENT_IDENTITY, PARENT_SESSION_ID

from tests.helpers.bare_request import bare_request
from tests.support.project_places import point_at_computer

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from src.services.running_commands import CommandOwner

ALICE = AgentIdentity.for_role("Alice", "Owner", capabilities=[])
HANA = AgentIdentity.for_role("Hana", "Owner", capabilities=[])
USER = AgentIdentity(agent_id="u1", human_role="normal", is_human=True)
EMAIL, PASSWORD = "long@test.io", "Password123!"


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch):
    """每題從沒有在跑的指令、沒有叫停過開始."""
    monkeypatch.setattr(running_commands, "_kill", lambda _proc: None)
    terminal.reset_async_state_for_test()
    yield
    terminal.reset_async_state_for_test()


def _command(**fields: Any) -> CommandOwner:
    """一條正在跑的指令的範圍（沒給的就沒有）."""
    base = {
        "identity": ALICE, "user_id": None, "sessions": (), "project_id": None, "folder": None,
        "since": running_commands.mark(), "turn_since": None,
    }
    return command_owner(**{**base, **fields})


def _stopped(owner: CommandOwner) -> bool:
    return running_commands.called_off(owner) is not None


# ── 專案：刪除、換資料夾 ──────────────────────────────────────────────────────────


@pytest.fixture
async def space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """專用空間 ``<工作區>/touka-projects``；清 HOME 換成記錄（當時有沒有先停掉）."""
    await init_db_async()
    workspace = (tmp_path / "workspace").resolve()
    anchor = workspace / PROJECT_ROOT_NAME
    anchor.mkdir(parents=True)
    monkeypatch.setattr(
        ui_sessions.resource_manager, "_get_workspace_root", AsyncMock(return_value=workspace)
    )
    monkeypatch.setattr(ui_sessions.resource_manager, "_is_docker", False)
    monkeypatch.setattr(project_binding, "configured_projects_root", lambda: anchor)
    monkeypatch.setattr(project_binding, "binding_lock", asyncio.Lock())
    monkeypatch.setattr(
        ui_sessions.session_service, "get_project_agent_ids", AsyncMock(return_value=[])
    )
    wipes: list[tuple[str, bool]] = []
    watched: dict[str, CommandOwner] = {}

    async def _wipe(name: str, _path: Path) -> None:
        wipes.append((name, name in watched and _stopped(watched[name])))

    monkeypatch.setattr(project_binding, "wipe_project_home", _wipe)

    def folder(name: str) -> str:
        (anchor / name).mkdir(exist_ok=True)
        watched[name] = _command(folder=name)
        return str(anchor / name)

    yield SimpleNamespace(folder=folder, watched=watched, wipes=wipes, workspace=workspace)
    async with get_async_db() as db:
        await db.execute("DELETE FROM projects WHERE id LIKE 'long-%'")
        await db.execute("DELETE FROM project_local_folders WHERE project_id LIKE 'long-%'")
        await db.commit()


async def _save(project_id: str, root: str, identity: AgentIdentity = USER) -> None:
    model = ui_sessions.ProjectModel(
        id=project_id, name=project_id, root_path=root, description=""
    )
    await ui_sessions.save_project(model, bare_request(), identity=identity)


async def test_deleting_a_project_stops_its_commands_then_clears_its_home(space):
    await _save("long-a", space.folder("a"))
    space.wipes.clear()
    space.watched["a"] = _command(folder="a")
    by_id, other = _command(project_id="long-a"), _command(project_id="long-b", folder="b")
    await ui_sessions.delete_project("long-a", identity=USER)
    assert _stopped(by_id) and not _stopped(other)
    assert space.wipes == [("a", True)]  # 清的時候已經停了


async def test_a_project_outside_the_dedicated_space_is_stopped_by_its_id(space):
    """專用空間以外的指令從個人空間開始跑，認不出資料夾：照專案編號停，沒有 HOME 可清."""
    root = space.workspace / "plain"
    root.mkdir()
    await _save("long-out", str(root))
    running = _command(project_id="long-out")
    await ui_sessions.delete_project("long-out", identity=USER)
    assert _stopped(running) and space.wipes == []


async def test_moving_a_project_stops_the_new_folder_first_and_the_old_one_last(
    space, monkeypatch: pytest.MonkeyPatch
):
    await _save("long-a", space.folder("old"))
    space.folder("new")
    space.watched["old"] = _command(folder="old")
    at_write: list[bool] = []
    write = ui_sessions._write_project

    async def _write(project: Any, identity: AgentIdentity, *checked: Any) -> None:
        at_write.append(_stopped(space.watched["old"]))
        await write(project, identity, *checked)

    monkeypatch.setattr(ui_sessions, "_write_project", _write)
    space.wipes.clear()
    await _save("long-a", str(space.workspace / PROJECT_ROOT_NAME / "new"))
    assert space.wipes == [("new", True)]
    assert at_write == [False]  # 舊資料夾的要寫入之後才停：寫入失敗就不該停
    assert _stopped(space.watched["old"])


async def test_pointing_a_project_at_the_computer_stops_the_folder_in_touka(space, monkeypatch):
    """原本的資料夾還記著（改回來時用），但沒有專案在用了：裡面的指令照樣全部停（ADR-0378）."""
    await _save("long-a", space.folder("a"))
    space.watched["a"] = _command(folder="a")
    by_id, other = _command(project_id="long-a"), _command(folder="b", project_id="long-b")
    await point_at_computer(monkeypatch, "long-a", USER)
    assert _stopped(space.watched["a"]) and _stopped(by_id) and not _stopped(other)


async def test_moving_a_project_outside_the_dedicated_space_stops_its_commands(space):
    """專用空間以外的指令拿著舊資料夾的讀寫權：照專案編號停."""
    old, new = space.workspace / "old", space.workspace / "new"
    old.mkdir()
    new.mkdir()
    await _save("long-out", str(old))
    running, other = _command(project_id="long-out"), _command(project_id="long-b")
    await _save("long-out", str(new))
    assert _stopped(running) and not _stopped(other)


async def test_renaming_a_project_stops_nothing(space):
    root = space.folder("a")
    await _save("long-a", root)
    running = _command(folder="a", project_id="long-a")
    await _save("long-a", root)
    await _save("long-a", f"{root}/")  # 只是換個寫法
    assert not _stopped(running)
    await project_binding.leave_folder("long-a", "", None)  # 沒有根目錄的專案只改名稱
    assert not _stopped(running)


async def test_a_refused_binding_never_stops_the_folders_owner(space):
    """填別人的資料夾會被拒絕：不能拿這個來停掉別人正在跑的指令."""
    root = space.folder("theirs")
    await _save("long-theirs", root)
    running = _command(folder="theirs")
    with pytest.raises(ToukaException):
        await _save("long-mine", root, AgentIdentity(agent_id="u2", human_role="normal",
                                                     is_human=True))
    assert not _stopped(running)


async def test_a_folder_someone_else_still_uses_is_left_alone(space):
    """舊資料裡兩個專案綁著同一個資料夾：一個移走，另一個的指令照跑."""
    await _save("long-a", space.folder("shared"))
    async with get_async_db() as db:
        await db.execute(
            "INSERT INTO projects (id, name, root_path, owner_user_id, updatedAt) "
            "VALUES (?, ?, ?, ?, ?)",
            ("long-b", "b", str(space.workspace / PROJECT_ROOT_NAME / "shared"), "u2", 1),
        )
        await db.commit()
    running = _command(folder="shared")
    moved = _command(folder="shared", project_id="long-a")
    root = str(space.workspace / PROJECT_ROOT_NAME / "shared")
    await project_binding.leave_folder("long-a", root, None)
    assert _stopped(moved) and not _stopped(running)


async def test_clearing_a_persons_projects_stops_those_projects(space):
    await _save("long-mine", space.folder("mine"))
    mine, other = _command(project_id="long-mine"), _command(project_id="long-other")
    assert await project_binding.clear_owned_projects("u1") == 1
    assert _stopped(mine) and not _stopped(other)


# ── 對話 ────────────────────────────────────────────────────────────────────────


async def test_deleting_a_conversation_stops_its_commands(monkeypatch: pytest.MonkeyPatch):
    mine, other = _command(sessions=("s1",)), _command(sessions=("s2",))
    at_delete: list[bool] = []

    async def _delete(*_args: Any) -> SimpleNamespace:
        at_delete.append(_stopped(mine))
        return SimpleNamespace(status="saved")

    row = {"agent_id": "Alice", "owner_user_id": "u1", "is_home": False}
    monkeypatch.setattr(ui_sessions, "session_service", SimpleNamespace(
        read_persistence_snapshot=AsyncMock(return_value=SimpleNamespace(session=row)),
        old_home_blocks_delete=AsyncMock(return_value=False),
        conditional_delete_session=_delete,
    ))
    monkeypatch.setattr(
        ui_sessions.mission_boards, "forget_conversation_board", AsyncMock(return_value=None)
    )
    await ui_sessions.delete_session("s1", "rev", USER)
    assert at_delete == [False] and _stopped(mine) and not _stopped(other)


async def test_a_conversation_that_was_not_deleted_keeps_its_commands(
    monkeypatch: pytest.MonkeyPatch
):
    running = _command(sessions=("s1",))
    row = {"agent_id": "Alice", "owner_user_id": "u1", "is_home": False}
    monkeypatch.setattr(ui_sessions, "session_service", SimpleNamespace(
        read_persistence_snapshot=AsyncMock(return_value=SimpleNamespace(session=row)),
        old_home_blocks_delete=AsyncMock(return_value=False),
        conditional_delete_session=AsyncMock(
            return_value=SimpleNamespace(status="failed", error_code="E")
        ),
    ))
    with pytest.raises(ToukaException):
        await ui_sessions.delete_session("s1", "rev", USER)
    assert not _stopped(running)


# ── 帳號與靈魂的主人：都經同一個寫檔入口 ────────────────────────────────────────────


@pytest.fixture
def accounts(tmp_path: Path) -> SimpleNamespace:
    auth = AuthService(users_file_path=str(tmp_path / "users.json"))
    auth.create_user("first@test.io", PASSWORD)  # 第一個是管理員，不能停權或刪掉
    user = auth.create_user(EMAIL, PASSWORD)
    service = UserService(auth_service=auth)
    service.add_owned_agent(user.id, ALICE)
    return SimpleNamespace(auth=auth, service=service, user_id=user.id)


def _reuse_refresh_token(accounts: SimpleNamespace) -> None:
    """舊的續期卡超過寬限再拿來換：當成卡被偷，撤銷全部."""
    token = accounts.auth.authenticate_user(EMAIL, PASSWORD)["refresh_token"]
    accounts.auth.refresh_access_token(token)

    def _age(users: list[Any]) -> None:
        for user in users:
            for session in user.refresh_sessions:
                if session.rotated_at is not None:
                    session.rotated_at -= 3600

    accounts.auth._atomic_users_write(_age)
    with pytest.raises(ToukaException):
        accounts.auth.refresh_access_token(token)


def _log_out(accounts: SimpleNamespace, *, everywhere: bool) -> None:
    token = accounts.auth.authenticate_user(EMAIL, PASSWORD)["refresh_token"]
    assert accounts.auth.logout_with_refresh_token(token, everywhere=everywhere)


ACCOUNT_CHANGES: dict[str, tuple[Callable[[SimpleNamespace], Any], bool, bool]] = {
    # 名稱 → （動作、停不停他開的、停不停他的靈魂的）
    "change_own_password": (
        lambda a: a.service.change_own_password(a.user_id, PASSWORD, "Another123!"), True, True
    ),
    "admin_sets_password": (
        lambda a: a.service.admin_update_user(a.user_id, {"password": "Another123!"}), True, True
    ),
    "suspended": (
        lambda a: a.service.admin_update_user(a.user_id, {"status": "suspended"}), True, True
    ),
    "deleted": (lambda a: a.service.delete_user(a.user_id), True, True),
    "log_out_everywhere": (lambda a: _log_out(a, everywhere=True), True, True),
    "refresh_token_reused": (_reuse_refresh_token, True, True),
    "soul_taken_away": (
        lambda a: a.service.admin_update_user(a.user_id, {"owned_agents": ["Hana"]}), False, True
    ),
    "log_out_here_only": (lambda a: _log_out(a, everywhere=False), False, False),
    "signing_in_again": (
        lambda a: a.auth.authenticate_user(EMAIL, PASSWORD), False, False
    ),
    "new_display_name": (
        lambda a: a.service.update_user_profile(a.user_id, {"display_name": "n"}), False, False
    ),
    "another_soul": (lambda a: a.service.add_owned_agent(a.user_id, HANA), False, False),
}


@pytest.mark.parametrize("name", ACCOUNT_CHANGES)
def test_what_each_account_change_stops(name: str, accounts: SimpleNamespace):
    change, stops_person, stops_soul = ACCOUNT_CHANGES[name]
    person, soul = _command(identity=HANA, user_id=accounts.user_id), _command()
    someone_else = _command(identity=HANA, user_id="someone-else")
    change(accounts)
    assert (_stopped(person), _stopped(soul)) == (stops_person, stops_soul)
    assert not _stopped(someone_else)


def test_losing_one_owner_of_a_shared_soul_stops_what_ran_unattended(accounts: SimpleNamespace):
    """第二位主人被停權：他排的心跳開的要停，第一位自己開的照跑."""
    first = next(user.id for user in accounts.auth.get_all_users() if user.id != accounts.user_id)
    accounts.service.add_owned_agent(first, ALICE)
    unattended, attended = _command(), _command(user_id=first)
    accounts.service.admin_update_user(accounts.user_id, {"status": "suspended"})
    assert (_stopped(unattended), _stopped(attended)) == (True, False)


def test_a_write_that_fails_stops_nothing(accounts: SimpleNamespace):
    running = _command(user_id=accounts.user_id)

    def _fail(users: list[Any]) -> None:
        users.clear()
        raise ValueError

    with pytest.raises(ValueError):
        accounts.auth._atomic_users_write(_fail)
    assert not _stopped(running)


async def test_signing_out_while_the_token_is_checked_still_counts(
    monkeypatch: pytest.MonkeyPatch
):
    """起點在驗卡之前記下：驗到一半才登出所有地方，這一輪之後的指令也不能跑."""

    def _verify(_token: str) -> AgentIdentity:
        running_commands.call_off({user_scope("u1")})
        return USER

    monkeypatch.setattr(identity_router.identity_service, "verify_token", _verify)
    request = bare_request()
    await identity_router.get_optional_identity(
        request, SimpleNamespace(credentials="token")
    )
    turn = getattr(request.state, TURN_MARK_KEY)
    assert _stopped(_command(user_id="u1", turn_since=turn))


def test_the_start_of_the_turn_reaches_the_commands_and_the_sub_agents():
    """聊天端點把起點放進 ctx，子代理複製 ctx 時跟著走；少了它，登出之後同一輪還能再開."""
    request, ctx = bare_request(), PipelineContext()
    setattr(request.state, TURN_MARK_KEY, 41)
    chat = OpenAIChatRequest(model="Alice", messages=[{"role": "user", "content": "hi"}])
    proxy_router._apply_chat_request_context(ctx, chat, request, USER)
    assert ctx.get(TURN_MARK_KEY) == 41
    assert subagent_tools._derive_context(ctx).get(TURN_MARK_KEY) == 41


# ── 系統還原 ─────────────────────────────────────────────────────────────────────


async def test_a_restore_stops_everything_and_nothing_starts_until_it_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    killed: list[Any] = []
    monkeypatch.setattr(
        system_router, "terminate_processes", lambda procs, _label: killed.extend(procs)
    )
    running = _command(user_id="u1")
    proc = _Proc(hold=True)
    process_registry.register(None, proc, agent_id="Alice")  # 驗證指令、git 只登記在這裡
    await system_router._stop_commands_for_restore()
    assert _stopped(running) and killed == [proc]
    assert _stopped(_command())  # 還原期間新的也不開

    def _fail(*_args: Any, **_kwargs: Any) -> None:
        raise OSError

    monkeypatch.setattr(system_router.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(system_router, "run_sync", _fail)
    monkeypatch.setattr(system_router.os, "_exit", lambda _code: None)
    await asyncio.to_thread(system_router._execute_restore, tmp_path / "s.py", tmp_path / "b.zip")
    assert not _stopped(_command())  # 失敗、沒有重啟：可以再開


async def test_a_restore_ends_the_commands_that_are_already_running(
    shell: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    """只擋新的不夠：還在跑的會一邊還原一邊寫."""
    monkeypatch.setattr(system_router, "terminate_processes", lambda _procs, _label: None)
    shell.make = lambda: _Proc(hold=True)
    handle = json.loads(await _run(background=True))
    async with asyncio.timeout(5):
        while not shell.spawned:
            await asyncio.sleep(0.01)
    async with asyncio.timeout(5):
        await system_router._stop_commands_for_restore()
    assert terminal._ASYNC_RESULTS[handle["execution_id"]]["status"] == "stopped"
    assert shell.killed == shell.spawned


async def test_a_restore_that_is_interrupted_while_stopping_lets_go(
    monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        running_commands, "stop", AsyncMock(side_effect=asyncio.CancelledError)
    )
    with pytest.raises(asyncio.CancelledError):
        await system_router._stop_commands_for_restore()
    assert system_router._last_restore.state == "failed"
    assert not _stopped(_command())


# ── 終端：替身行程 ────────────────────────────────────────────────────────────────


class _Proc:
    """照給的內容輸出；``hold`` 時輸出完等到被殺才結束."""

    def __init__(self, chunks: tuple[bytes, ...] = (), *, hold: bool = False) -> None:
        self.returncode: int | None = None
        self.stdout = self
        self._chunks = list(chunks)
        self._loop = asyncio.get_running_loop()
        self._done = asyncio.Event()
        if not hold:
            self.finish(0)

    async def read(self, _size: int = -1) -> bytes:
        if self._chunks:
            return self._chunks.pop(0)
        await self._done.wait()
        return b""

    async def wait(self) -> int | None:
        await self._done.wait()
        return self.returncode

    def finish(self, code: int) -> None:
        if self.returncode is None:
            self.returncode = code
            self._done.set()


@pytest.fixture
def shell(monkeypatch: pytest.MonkeyPatch, zone_data_root) -> SimpleNamespace:
    """替身的 spawn：``make`` 決定行程、``during`` 在開行程的途中執行."""
    state = SimpleNamespace(
        make=lambda: _Proc(), during=lambda: None, spawned=[], killed=[], seconds=[]
    )

    async def _spawn(*_argv: Any, **_kwargs: Any) -> _Proc:
        proc = state.make()
        state.spawned.append(proc)
        state.during()
        return proc

    def _kill(proc: _Proc) -> None:
        state.killed.append(proc)
        proc._loop.call_soon_threadsafe(proc.finish, -9)

    limit = terminal.executor_max_seconds
    monkeypatch.setattr(
        terminal, "executor_max_seconds", lambda s: (state.seconds.append(s), limit(s))[1]
    )
    monkeypatch.setattr(terminal, "spawn_exec", _spawn)
    monkeypatch.setattr(terminal, "terminate_process_tree", _kill)
    monkeypatch.setattr(running_commands, "_kill", _kill)
    monkeypatch.setattr(session_service, "get_session_by_id", AsyncMock(return_value=None))
    monkeypatch.setattr(terminal, "session_project_id", AsyncMock(return_value="p1"))
    scope = ProjectScope("ok", name="Game")
    monkeypatch.setattr(command_ownership, "structural_scope", lambda _root, _anchor: scope)
    return state


async def _run(identity: AgentIdentity = ALICE, ctx: dict[str, Any] | None = None, **over: Any):
    base = {"identity": identity, "human_principal_id": "u1", PARENT_SESSION_ID: "parent"}
    values = {"auth_level": "Manual", "_hitl_preapproved": True, "session_id": "s1"}
    values.update(over)
    return await terminal.execute_command(
        "ls", identity, _ctx={**base, **(ctx or {})}, **values
    )


async def _settled(execution_id: str) -> dict[str, Any]:
    record = terminal._ASYNC_RESULTS[execution_id]
    async with asyncio.timeout(5):
        while not record["_task"].done():
            await asyncio.sleep(0.01)
    return record


CALLED_OFF_BY = {
    "user": user_scope("u1"),
    "session": session_scope("s1"),
    "parent_session": session_scope("parent"),
    "soul": soul_scope(ALICE),
    "dispatching_soul": soul_scope(HANA),
    "project": project_scope("p1"),
    "folder": folder_scope("Game"),
}


@pytest.mark.parametrize("background", [False, True], ids=["foreground", "background"])
@pytest.mark.parametrize("scope", CALLED_OFF_BY.values(), ids=CALLED_OFF_BY)
async def test_a_command_called_off_while_it_starts_is_ended(
    shell: SimpleNamespace, scope: str, background: bool
):
    """停的那一刻行程還沒登記、沒有人殺得到它：登記之後再看一次，自己收掉."""
    shell.make = lambda: _Proc(hold=True)
    shell.during = lambda: running_commands.call_off({scope})
    ctx = {PARENT_IDENTITY: HANA}
    if background:
        handle = json.loads(await _run(ctx=ctx, background=True))
        result = (await _settled(handle["execution_id"]))["result"]
    else:
        async with asyncio.timeout(5):  # 沒收掉的話會一直等
            result = await _run(ctx=ctx)
    assert json.loads(result)["reason"] == "command_called_off"
    assert shell.killed == shell.spawned and len(shell.spawned) == 1


async def test_a_command_called_off_while_the_sandbox_is_prepared_never_starts(
    shell: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    """挑執行器、掃專案可能要好幾秒：這期間被叫停，行程根本不開."""
    prepare = terminal.prepare_command

    async def _prepare(*args: Any, **kwargs: Any) -> Any:
        running_commands.call_off({user_scope("u1")})
        return await prepare(*args, **kwargs)

    monkeypatch.setattr(terminal, "prepare_command", _prepare)
    assert json.loads(await _run())["reason"] == "command_called_off"
    assert shell.spawned == []


@pytest.mark.parametrize("scope", CALLED_OFF_BY.values(), ids=CALLED_OFF_BY)
async def test_a_running_command_is_stopped_and_says_why(shell: SimpleNamespace, scope: str):
    shell.make = lambda: _Proc((b"so far\n",), hold=True)
    foreground = asyncio.create_task(_run(ctx={PARENT_IDENTITY: HANA}))
    handle = json.loads(await _run(ctx={PARENT_IDENTITY: HANA}, background=True))
    async with asyncio.timeout(5):
        while len(shell.spawned) < 2:
            await asyncio.sleep(0.01)
    async with asyncio.timeout(5):  # 沒收掉的話會一直等
        assert await running_commands.stop({scope}) == 2
        assert json.loads(await foreground)["reason"] == "command_called_off"
    record = await _settled(handle["execution_id"])
    assert record["status"] == "stopped"
    assert json.loads(record["result"])["reason"] == "command_called_off"
    assert len(shell.killed) == 2 and not running_commands._commands


async def test_signing_out_everywhere_also_stops_the_rest_of_that_reply(shell: SimpleNamespace):
    turn = running_commands.mark()
    running_commands.call_off({user_scope("u1")})
    assert json.loads(await _run(ctx={TURN_MARK_KEY: turn}))["reason"] == "command_called_off"
    assert shell.spawned == []
    assert "[EXIT_CODE: 0]" in await _run(ctx={TURN_MARK_KEY: running_commands.mark()})


async def test_a_rerun_belongs_to_the_person_who_asked_for_it(shell: SimpleNamespace):
    """重新觸發的心跳沒有人在場，但是某個人按的：那個人登出之後，它開的也不能再跑."""
    ctx = {"human_principal_id": None, RUNS_FOR_KEY: "u9", TURN_MARK_KEY: running_commands.mark()}
    assert "[EXIT_CODE: 0]" in await _run(ctx=ctx)
    for scope in (user_scope("u9"), unattended_scope(ALICE)):  # 按的人、原本排的人（主人）
        ctx[TURN_MARK_KEY] = running_commands.mark()
        running_commands.call_off({scope})
        assert json.loads(await _run(ctx=ctx))["reason"] == "command_called_off"


def test_a_person_running_a_tool_directly_owns_the_command():
    """除錯頁直接以管理員的身分執行：上下文裡沒有人，但停權他時也要停."""
    since = running_commands.mark()
    owner = command_ownership.call_owner(USER, {}, None, None, None, since)
    running_commands.call_off({user_scope("u1")})
    assert _stopped(owner)


async def test_stopped_while_waiting_for_approval_never_runs(
    shell: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    asked, answer = asyncio.Event(), asyncio.Event()

    async def _approve(*_args: Any, **_kwargs: Any) -> tuple[bool, dict[str, Any]]:
        asked.set()
        await answer.wait()
        return True, {}

    monkeypatch.setattr(terminal, "_is_touka_ui_available", lambda: True)
    monkeypatch.setattr(terminal_router, "request_approval", _approve)
    monkeypatch.setattr(terminal, "_classify_command_strategy", lambda *_a, **_k: "CONFIRM")
    handle = json.loads(await _run(_hitl_preapproved=False))
    await asyncio.wait_for(asked.wait(), 5)
    async with asyncio.timeout(5):
        await running_commands.stop({project_scope("p1")})
    answer.set()
    record = await _settled(handle["execution_id"])
    assert record["status"] == "stopped" and shell.spawned == []


# ── 時間上限 ─────────────────────────────────────────────────────────────────────

SUBAGENT = AgentIdentity(agent_id="__subagent_0123abcd__", agent_role="Subagent")
LIMITS = [
    # （背景、給的值、身分、ctx）→ 用的秒數；None 是拒絕
    (False, None, ALICE, {}, 120), (False, 1, ALICE, {}, 1), (False, 600, ALICE, {}, 600),
    (False, 601, ALICE, {}, None), (False, 0, ALICE, {}, None), (False, -5, ALICE, {}, None),
    (False, "600", ALICE, {}, None), (False, True, ALICE, {}, None), (False, 1.5, ALICE, {}, None),
    (True, None, ALICE, {}, 600), (True, 28_800, ALICE, {}, 28_800), (True, 60, ALICE, {}, 60),
    (True, 28_801, ALICE, {}, None), (True, 59, ALICE, {}, None),
    (True, 601, SUBAGENT, {"subagent_run": True}, None), (True, 601, SUBAGENT, {}, None),
    (True, 600, SUBAGENT, {"subagent_run": True}, 600),
    (False, 600, SUBAGENT, {"subagent_run": True}, 600),
    (True, 601, ALICE, {"incognito": True}, None), (True, 600, ALICE, {"incognito": True}, 600),
    (False, 600, ALICE, {"incognito": True}, 600),
]


@pytest.mark.parametrize(("background", "given", "identity", "ctx", "expected"), LIMITS)
async def test_how_long_a_command_may_run(
    shell: SimpleNamespace, background, given, identity, ctx, expected
):
    result = await _run(identity, ctx, background=background, timeout_seconds=given)
    if expected is None:
        payload = json.loads(result)
        assert payload["error_class"] == "validation_error" and shell.spawned == []
        assert "timeout_seconds" in payload["message"]
        return
    if background:
        handle = json.loads(result)
        assert f"after {expected} seconds" in handle["message"]
        await _settled(handle["execution_id"])
    assert shell.seconds == [expected]  # 本機逾時與執行器的上限都照它


async def test_a_command_that_runs_out_of_time_is_killed(shell: SimpleNamespace):
    shell.make = lambda: _Proc((b"working\n",), hold=True)
    result = await _run(timeout_seconds=1)
    assert "working" in result and "timed out after 1 seconds" in result
    assert shell.killed == shell.spawned


def test_the_tool_tells_the_model_the_real_limits():
    schema = terminal.EXECUTE_COMMAND_SCHEMA["function"]
    prop = schema["parameters"]["properties"]["timeout_seconds"]
    assert prop["maximum"] == command_limits.BACKGROUND_MAX_SECONDS
    for number in (
        command_limits.FOREGROUND_DEFAULT_SECONDS, command_limits.FOREGROUND_MAX_SECONDS,
        command_limits.BACKGROUND_MAX_SECONDS, command_limits.MAX_RUNNING_IN_BACKGROUND,
    ):
        assert str(number) in schema["description"]


# ── 同時數與結果的保留 ────────────────────────────────────────────────────────────


async def test_at_most_four_background_commands_per_agent(shell: SimpleNamespace):
    shell.make = lambda: _Proc(hold=True)
    started = [json.loads(await _run(background=True)) for _ in range(4)]
    assert {r["_shown_in"] for r in terminal._ASYNC_RESULTS.values()} == {("parent", "Alice")}
    refused = json.loads(await _run(background=True))
    assert refused["reason"] == "too_many_background_commands"
    assert [item["execution_id"] for item in refused["running"]] == [
        handle["execution_id"] for handle in started
    ]
    assert refused["in_other_conversations"] == 0
    assert json.loads(await _run(HANA, background=True))["status"] == "running"  # 各算各的
    for elsewhere in ({"session_id": "s2"}, {"ctx": {"human_principal_id": "u2"}}):
        hidden = json.loads(await _run(background=True, **elsewhere))  # 別段對話、別人的只說數量
        assert (hidden["running"], hidden["in_other_conversations"]) == ([], 4)
    await terminal.stop_command(started[0]["execution_id"], identity=ALICE)
    assert json.loads(await _run(background=True))["status"] == "running"


async def test_commands_waiting_for_approval_count_too(
    shell: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    """一次排十張核准、再全部按同意，也不能同時跑超過四條；卡上寫得出最多跑多久."""
    shown: list[str] = []

    async def _wait(_id: str, _who: Any, text: str, **_kwargs: Any) -> tuple[bool, dict[str, Any]]:
        shown.append(text)
        await asyncio.sleep(60)
        return True, {}

    monkeypatch.setattr(terminal_router, "request_approval", _wait)
    monkeypatch.setattr(terminal, "_is_touka_ui_available", lambda: True)
    monkeypatch.setattr(terminal, "_classify_command_strategy", lambda *_a, **_k: "CONFIRM")
    waiting = [
        json.loads(await _run(
            background=True, timeout_seconds=28_800, _hitl_preapproved=False
        ))["status"]
        for _ in range(4)
    ]
    assert waiting == ["approval_pending"] * 4
    assert {r["_shown_in"] for r in terminal._ASYNC_RESULTS.values()} == {("parent", "Alice")}
    for background in (True, False):  # 沒說要在背景跑，等核准的也是在背景等
        refused = json.loads(await _run(background=background, _hitl_preapproved=False))
        assert refused["reason"] == "too_many_background_commands"
    await asyncio.sleep(0.05)
    assert shown == ["ls\n# Stops after 28800 seconds."] * 4


async def test_results_still_running_are_never_dropped(
    shell: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(terminal, "_MAX_ASYNC_RESULTS", 2)
    shell.make = lambda: _Proc(hold=True)
    long_one = json.loads(await _run(background=True))["execution_id"]
    while not shell.spawned:  # 行程真的開了才換替身
        await asyncio.sleep(0.01)
    shell.make = _Proc
    short = []
    for _ in range(4):
        short.append(json.loads(await _run(background=True))["execution_id"])
        await _settled(short[-1])
    assert long_one in terminal._ASYNC_RESULTS
    assert short[0] not in terminal._ASYNC_RESULTS and short[-1] in terminal._ASYNC_RESULTS
    probe = json.loads(await terminal.get_command_result(long_one, identity=ALICE))
    assert probe["status"] == "running" and probe["time_limit_seconds"] == 600


# ── 輸出 ─────────────────────────────────────────────────────────────────────────


async def test_one_endless_line_is_read_to_the_end(shell: SimpleNamespace):
    """以前一行超過 64 KB 會出錯、行程也沒收掉；字元被切在兩段中間也要接得起來."""
    word = "字".encode()
    shell.make = lambda: _Proc((b"x" * 200_000 + word[:1], word[1:], b"END"))
    result = await _run()
    assert "x字END" in result and "[EXIT_CODE: 0]" in result


async def test_output_that_cannot_be_read_still_ends_the_process(shell: SimpleNamespace):
    class _Broken(_Proc):
        async def read(self, _size: int = -1) -> bytes:
            raise OSError("pipe")

    shell.make = lambda: _Broken(hold=True)
    assert "Unexpected Error" in await _run()
    assert shell.killed == shell.spawned


async def test_hours_of_output_keep_only_the_head_and_the_tail(shell: SimpleNamespace):
    megabyte = b"m" * (1024 * 1024)
    shell.make = lambda: _Proc((b"START\n", *([megabyte] * 8), b"\nFINISH"))
    result = await _run()
    assert len(result) < MAX_SAVED_OUTPUT_BYTES + 10_000
    assert "START" in result and "FINISH" in result and "bytes omitted" in result


async def test_live_output_is_merged_instead_of_one_event_per_line(shell: SimpleNamespace):
    """一則回覆的片段數有上限：話多的指令不能每一行送一個事件."""
    events: list[dict[str, Any]] = []

    async def _emit(event: dict[str, Any]) -> None:
        events.append(event)

    shell.make = lambda: _Proc(tuple(b"line %d\n" % i for i in range(5000)))
    result = await _run(_emit_event=_emit, _call_id="c1")
    assert "line 4999" in result
    assert 1 <= len(events) <= 10
    assert "line 4999" in json.dumps(events[-1])
    assert all(len(json.dumps(event)) < LIVE_MAX_CHARS * 2 for event in events)


async def test_live_output_arrives_while_a_quiet_command_still_runs(shell: SimpleNamespace):
    """累積的輸出不等下一段才送：指令安靜下來也看得到最後印的東西."""
    events: list[str] = []

    async def _emit(event: dict[str, Any]) -> None:
        events.append(json.dumps(event))

    shell.make = lambda: _Proc((b"one\n", b"two\n"), hold=True)
    task = asyncio.create_task(_run(_emit_event=_emit, _call_id="c1"))
    async with asyncio.timeout(5):
        while not any("two" in event for event in events):
            await asyncio.sleep(0.02)
    assert not task.done()
    shell.spawned[0].finish(0)
    await task


def test_the_output_of_a_record_without_any_is_empty():
    assert terminal._output_so_far({}).text() == ""
    kept = CommandOutput("x")
    assert terminal._output_so_far({"output": kept}) is kept
