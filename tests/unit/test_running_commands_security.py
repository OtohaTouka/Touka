"""指令屬於誰、狀態改變時停哪些（ADR-0363 第 2 節）：純邏輯，不開行程."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest
from src.models.identity import AgentIdentity
from src.models.user import User
from src.services import running_commands as rc
from src.services.running_commands import CalledOffError, RunningCommands
from src.utils.user_access import access_snapshot, lost_access

if TYPE_CHECKING:
    from src.services.running_commands import CommandOwner

ALICE = AgentIdentity.from_str("Alice")
HANA = AgentIdentity.from_str("Hana")


def _owner(commands: RunningCommands, **fields) -> CommandOwner:
    since = commands.mark()
    base = {
        "identity": ALICE, "user_id": "u1", "sessions": ("s1",), "project_id": "p1",
        "folder": "Game", "since": since, "turn_since": None,
    }
    return rc.command_owner(**{**base, **fields})


SCOPES = {
    "user": rc.user_scope("u1"),
    "session": rc.session_scope("s1"),
    "project": rc.project_scope("p1"),
    "folder": rc.folder_scope("gAME"),  # 資料夾名不分大小寫（偏嚴）
    "soul": rc.soul_scope(AgentIdentity.from_str("ALICE")),
    "everything": rc.EVERYTHING,
}


@pytest.mark.parametrize("scope", SCOPES.values(), ids=SCOPES)
def test_every_scope_calls_the_command_off(scope: str):
    commands = RunningCommands()
    owner = _owner(commands)
    assert commands.called_off(owner) is None
    commands.call_off({scope})
    found = commands.called_off(owner)
    assert isinstance(found, CalledOffError) and found.why


@pytest.mark.parametrize(
    "scope",
    [
        rc.user_scope("u2"), rc.session_scope("s2"), rc.project_scope("p2"),
        rc.folder_scope("Other"), rc.soul_scope(HANA), rc.session_scope("u1"),
    ],
)
def test_other_scopes_leave_it_alone(scope: str):
    commands = RunningCommands()
    owner = _owner(commands)
    commands.call_off({scope})
    assert commands.called_off(owner) is None


def test_a_command_started_afterwards_is_not_called_off():
    commands = RunningCommands()
    commands.call_off(set(SCOPES.values()))
    assert commands.called_off(_owner(commands)) is None


def test_the_rest_of_the_turn_stays_stopped_for_people_conversations_and_souls():
    """登出之後，同一輪回覆再開的指令也不能跑；換資料夾之後照新的資料夾跑就可以."""
    for name, stays in {
        "user": True, "session": True, "soul": True, "project": False, "folder": False,
    }.items():
        commands = RunningCommands()
        turn = commands.mark()
        commands.call_off({SCOPES[name]})
        later = _owner(commands, turn_since=turn)
        assert (commands.called_off(later) is not None) is stays, name


def test_nothing_runs_while_a_backup_is_restored():
    commands = RunningCommands()
    commands.hold_everything()
    assert commands.called_off(_owner(commands)) is not None
    commands.release_everything()
    assert commands.called_off(_owner(commands)) is None


def test_a_failed_restore_does_not_let_go_of_another_one():
    """兩次還原重疊：先失敗的那次放開之後，另一次還在跑，照樣什麼都不開."""
    commands = RunningCommands()
    owner = _owner(commands)
    commands.hold_everything()
    commands.hold_everything()
    commands.release_everything()
    assert commands.called_off(owner) is not None
    commands.release_everything()
    assert commands.called_off(owner) is None


def test_only_unattended_commands_are_in_the_unattended_scope():
    """有人在場的指令只跟著那個人：別的主人登出時不停；子代理連派它的靈魂一起算."""
    commands = RunningCommands()
    attended = _owner(commands)
    alone = _owner(commands, user_id=None)
    sub_agent = _owner(commands, identity=HANA, user_id=None, dispatcher=ALICE)
    commands.call_off({rc.unattended_scope(AgentIdentity.from_str("ALICE"))})
    assert commands.called_off(attended) is None
    for owner in (alone, sub_agent):
        assert "an owner of this soul" in commands.called_off(owner).why


def test_a_loop_that_closes_in_between_does_not_fail_the_change():
    """使用者檔已經寫好了：Touka 剛好在關閉，不能讓改帳號的人看到錯誤."""
    commands = RunningCommands()

    def _closed(*_args):
        raise RuntimeError

    commands._loop = SimpleNamespace(is_closed=lambda: False, call_soon_threadsafe=_closed)
    owner = _owner(commands)
    commands.stop_soon({rc.user_scope("u1")})
    assert commands.called_off(owner) is not None


def test_letting_go_without_holding_does_not_break_the_next_restore():
    commands = RunningCommands()
    commands.release_everything()
    assert commands.called_off(_owner(commands)) is None
    commands.hold_everything()
    assert commands.called_off(_owner(commands)) is not None


def test_missing_owners_are_never_matched():
    """沒有人、對話或專案的指令（心跳）不能因為空值對上別人的."""
    commands = RunningCommands()
    owner = _owner(commands, user_id=None, sessions=(None, ""), project_id=None, folder=None)
    commands.call_off({rc.user_scope(""), rc.session_scope(""), rc.project_scope("")})
    assert commands.called_off(owner) is None


@pytest.mark.asyncio
async def test_stop_cancels_background_work_and_kills_foreground_processes():
    killed: list[str] = []
    commands = RunningCommands(kill=killed.append)
    reasons: list[Exception] = []
    stopped, other = asyncio.Event(), asyncio.Event()

    async def _work(done: asyncio.Event) -> None:
        try:
            await asyncio.sleep(60)
        finally:
            done.set()

    mine = commands.add(_owner(commands))
    mine.task = asyncio.create_task(_work(stopped))
    mine.on_stop = reasons.append
    foreground = commands.add(_owner(commands))
    foreground.proc = "foreground"
    theirs = commands.add(_owner(commands, project_id="p2", folder="Other"))
    theirs.task = asyncio.create_task(_work(other))
    await asyncio.sleep(0)

    assert await commands.stop({rc.project_scope("p1")}) == 2
    assert stopped.is_set() and not other.is_set()
    assert killed == ["foreground"]
    assert [type(reason) for reason in reasons] == [CalledOffError]
    theirs.task.cancel()


@pytest.mark.asyncio
async def test_stop_agent_matches_the_agent_whatever_the_case():
    commands = RunningCommands()
    tasks = []
    for identity in (ALICE, HANA):
        command = commands.add(_owner(commands, identity=identity))
        command.task = asyncio.create_task(asyncio.sleep(60))
        tasks.append(command.task)
    assert await commands.stop_agent(AgentIdentity.from_str("ALICE"), ValueError()) == 1
    assert [task.done() for task in tasks] == [True, False]
    tasks[1].cancel()


@pytest.mark.asyncio
async def test_stop_soon_works_from_another_thread_and_spares_newer_commands():
    killed: list[str] = []
    commands = RunningCommands(kill=killed.append)
    commands.add(_owner(commands)).proc = "old"
    worker = threading.Thread(target=commands.stop_soon, args=({rc.user_scope("u1")},))
    worker.start()
    worker.join()
    commands.add(_owner(commands)).proc = "new"  # 重新登入之後開的
    for _ in range(100):
        await asyncio.sleep(0.01)
        if killed:
            break
    assert killed == ["old"]


def test_stop_soon_without_a_running_loop_still_counts():
    commands = RunningCommands()
    owner = _owner(commands)
    commands.stop_soon({rc.user_scope("u1")})
    assert commands.called_off(owner) is not None


def _user(user_id: str = "u1", **fields) -> User:
    base = {"id": user_id, "email": f"{user_id}@e.com", "hashed_password": "x", "role": "user"}
    return User(**{**base, **fields})


LOST = {
    "deleted": ([_user(), _user("u2")], [_user("u2")], {rc.user_scope("u1")}),
    "suspended": ([_user()], [_user(status="suspended")], {rc.user_scope("u1")}),
    # 心跳用主人的授權跑：帳號不能用了，他的靈魂開的也停
    "suspended_with_a_soul": (
        [_user(owned_agents=["Alice"])], [_user(owned_agents=["Alice"], status="suspended")],
        {rc.user_scope("u1"), rc.unattended_scope(ALICE)},
    ),
    # 同一個靈魂還有別的主人：沒有人的時候開的照樣停，另一位自己開的不停（沒有靈魂的範圍）
    "suspended_but_shared": (
        [_user(owned_agents=["Alice", "Hana"]), _user("u2", owned_agents=["Alice"])],
        [_user(owned_agents=["Alice", "Hana"], status="suspended"),
         _user("u2", owned_agents=["Alice"])],
        {rc.user_scope("u1"), rc.unattended_scope(ALICE), rc.unattended_scope(HANA)},
    ),
    "suspended_and_handed_over": (
        [_user(owned_agents=["Alice"]), _user("u2")],
        [_user(status="suspended"), _user("u2", owned_agents=["Alice"])],
        {rc.user_scope("u1"), rc.unattended_scope(ALICE), rc.soul_scope(ALICE)},
    ),
    "deleted_with_a_soul": (
        [_user(owned_agents=["Alice"]), _user("u2")], [_user("u2")],
        {rc.user_scope("u1"), rc.unattended_scope(ALICE), rc.soul_scope(ALICE)},
    ),
    "no_longer_admin": (
        [_user(role="admin", owned_agents=["Alice"])], [_user(owned_agents=["Alice"])],
        {rc.user_scope("u1")},
    ),
    "signed_out_everywhere": (
        [_user(tokens_revoked_at=5)], [_user(tokens_revoked_at=9)], {rc.user_scope("u1")},
    ),
    "password": (
        [_user(password_changed_at=None)], [_user(password_changed_at=9)], {rc.user_scope("u1")},
    ),
    "soul_taken_away": (
        [_user(owned_agents=["Alice", "Hana"])], [_user(owned_agents=["Hana"])],
        {rc.soul_scope(ALICE)},
    ),
    "soul_moved": (
        [_user(owned_agents=["Alice"]), _user("u2")],
        [_user(), _user("u2", owned_agents=["Alice"])],
        {rc.soul_scope(ALICE)},
    ),
}


@pytest.mark.parametrize(("before", "after", "scopes"), LOST.values(), ids=LOST)
def test_what_a_change_to_the_accounts_stops(before, after, scopes):
    assert lost_access(access_snapshot(before), access_snapshot(after)) == scopes


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ([_user()], [_user(display_name="new")]),
        ([_user()], [_user(), _user("u2")]),
        ([_user()], [_user(owned_agents=["Alice"])]),
        ([_user()], [_user(role="admin")]),
        ([_user(owned_agents=["Alice"], status="suspended")], [_user(owned_agents=["Alice"])]),
        (
            [_user(owned_agents=["Alice"])],
            [_user(owned_agents=["Alice"]), _user("u2", owned_agents=["Alice"])],
        ),
    ],
    ids=["profile", "new_user", "first_owner", "becomes_admin", "let_back_in", "second_owner"],
)
def test_changes_that_take_nothing_away_stop_nothing(before, after):
    assert lost_access(access_snapshot(before), access_snapshot(after)) == set()
